import { useState, type FormEvent } from 'react'
import type { BrowserSessionBootstrap } from '../../api/browserSession'
import type { ApiClient } from '../../api/client'
import {
  createCustomProvider,
  customBaseUrlProblem,
  deleteCustomProvider,
  rememberCustomProvider,
  testCustomProvider,
  type CustomProvider,
  type CustomProviderTest,
} from '../../api/customProviders'
import { ApiError, isAuthenticationError, isCsrfAuthorizationError } from '../../api/errors'
import { configureProvider, refreshProviderModels, type CustomProviderName } from '../../api/providers'
import { useProtectedSurface } from '../../components/ProtectedSurface'

type Props = {
  client: ApiClient
  bootstrap: BrowserSessionBootstrap
  /** Absent while registering a new one. */
  saved?: CustomProvider
  /** The catalog is refreshed right after saving; `catalogOk` tells whether the server listed its models. */
  onSaved: (provider: CustomProviderName, catalogOk: boolean) => void
  onDeleted?: () => void
}

type Outcome = { tone: 'success' | 'error'; text: string }
type Pending = 'save' | 'test' | 'delete' | null

/** Name, address and key of an OpenAI-compatible API, for a new provider and for a saved one. */
export function CustomProviderSetup({ client, bootstrap, saved, onSaved, onDeleted }: Props) {
  const protectedSurface = useProtectedSurface()
  const [name, setName] = useState(saved?.display_name ?? '')
  const [baseUrl, setBaseUrl] = useState(saved?.base_url ?? '')
  const [apiKey, setApiKey] = useState('')
  const [enabled, setEnabled] = useState(saved?.enabled ?? true)
  const [pending, setPending] = useState<Pending>(null)
  const [outcome, setOutcome] = useState<Outcome | null>(null)
  const [touched, setTouched] = useState(false)

  const urlProblem = customBaseUrlProblem(baseUrl)
  const nameProblem = name.trim() ? null : 'Dê um nome para reconhecer este provedor.'
  const shownUrlProblem = urlProblem && (touched || baseUrl.trim()) ? urlProblem : null
  const blocked = pending !== null || bootstrap.status === 'missing_csrf'

  async function run(kind: Exclude<Pending, null>, action: () => Promise<Outcome | null>) {
    setPending(kind)
    setOutcome(null)
    try {
      setOutcome(await action())
    } catch (error) {
      setOutcome({ tone: 'error', text: requestErrorText(error) })
    } finally {
      setPending(null)
    }
  }

  function handleTest() {
    setTouched(true)
    if (blocked || urlProblem) return
    void run('test', async () =>
      testOutcome(await testCustomProvider(client, { baseUrl: baseUrl.trim(), apiKey: apiKey.trim(), provider: saved?.provider })),
    )
  }

  function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setTouched(true)
    if (blocked || urlProblem || nameProblem) return
    void run('save', async () => {
      const provider = await save()
      setApiKey('')
      let catalogOk = false
      if (enabled) {
        try {
          await refreshProviderModels(client, provider)
          catalogOk = true
        } catch {
          // Saved anyway: the server may be off now, and its models can be typed by hand.
        }
      }
      onSaved(provider, catalogOk)
      if (!enabled) return { tone: 'success', text: 'Provedor salvo e desativado.' }
      return catalogOk
        ? { tone: 'success', text: 'Provedor salvo e catálogo atualizado.' }
        : { tone: 'error', text: 'Provedor salvo, mas não foi possível ler os modelos. Use "Testar conexão" para ver o motivo ou adicione os modelos manualmente.' }
    })
  }

  async function save(): Promise<CustomProviderName> {
    const input = { displayName: name.trim(), baseUrl: baseUrl.trim(), apiKey: apiKey.trim() }
    if (!saved) return (await createCustomProvider(client, input)).provider
    const state = await configureProvider(client, saved.provider, { ...input, enabled })
    const savedUrl = typeof state.extra.base_url === 'string' ? state.extra.base_url : input.baseUrl
    rememberCustomProvider({ provider: saved.provider, display_name: input.displayName, base_url: savedUrl, enabled })
    setBaseUrl(savedUrl)
    return saved.provider
  }

  function handleDelete() {
    if (!saved || blocked) return
    if (!window.confirm(`Excluir ${saved.display_name}? As chaves e os modelos deste provedor também serão apagados.`)) return
    void run('delete', async () => {
      await deleteCustomProvider(client, saved.provider)
      onDeleted?.()
      return null
    })
  }

  return (
    <form className="ollama-flow custom-provider-flow" onSubmit={handleSubmit} noValidate {...protectedSurface}>
      <section className="ollama-flow__connection" aria-labelledby="custom-provider-title">
        <div className="ollama-flow__section-heading">
          <div>
            <p className="ollama-flow__kicker">API COMPATÍVEL COM OPENAI</p>
            <h3 id="custom-provider-title">{saved ? 'Configuração de conexão' : 'Conecte seu próprio servidor ou API'}</h3>
          </div>
          <span>http ou https</span>
        </div>

        <div className="ollama-flow__fields">
          <div className="ollama-flow__field">
            <label htmlFor="custom-provider-name">Nome</label>
            <input
              id="custom-provider-name"
              type="text"
              value={name}
              maxLength={80}
              autoComplete="off"
              aria-invalid={touched && nameProblem !== null}
              aria-describedby="custom-provider-name-hint"
              onChange={(event) => setName(event.target.value)}
              placeholder="Ex.: LM Studio"
            />
            <small id="custom-provider-name-hint">{(touched && nameProblem) || 'É assim que ele aparece na escolha de modelos.'}</small>
          </div>

          <div className="ollama-flow__field">
            <label htmlFor="custom-provider-url">URL da API</label>
            <input
              id="custom-provider-url"
              type="url"
              value={baseUrl}
              autoComplete="off"
              spellCheck={false}
              aria-invalid={shownUrlProblem !== null}
              aria-describedby="custom-provider-url-hint"
              onChange={(event) => { setBaseUrl(event.target.value); setOutcome(null) }}
              placeholder="http://localhost:1234/v1"
            />
            <small id="custom-provider-url-hint">{shownUrlProblem ?? 'Se a URL não tiver caminho, o Orin usa /v1.'}</small>
          </div>

          <div className="ollama-flow__field">
            <label htmlFor="custom-provider-key">Chave de API</label>
            <input
              id="custom-provider-key"
              type="password"
              value={apiKey}
              autoComplete="off"
              aria-describedby="custom-provider-key-hint"
              onChange={(event) => setApiKey(event.target.value)}
              placeholder={saved ? 'Deixe em branco para manter a atual' : 'Opcional'}
            />
            <small id="custom-provider-key-hint">Só é necessária se o servidor exigir. Depois de salva, não é exibida de novo.</small>
          </div>
        </div>

        <div className="ollama-flow__footer">
          {saved ? (
            <label className="provider-panel__toggle" htmlFor="custom-provider-enabled">
              <input id="custom-provider-enabled" type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />
              <span>
                <strong>Disponibilizar para os agentes</strong>
                <small>Permite escolher os modelos deste provedor.</small>
              </span>
            </label>
          ) : <span />}
          <div className="ollama-flow__actions">
            <button type="button" className="button button--secondary" disabled={blocked} onClick={handleTest}>
              {pending === 'test' ? 'Testando conexão…' : 'Testar conexão'}
            </button>
            <button type="submit" className="button button--primary" disabled={blocked}>
              {pending === 'save' ? 'Salvando…' : 'Salvar'}
            </button>
            {saved && (
              <button type="button" className="button button--secondary button--danger" disabled={blocked} onClick={handleDelete}>
                {pending === 'delete' ? 'Excluindo…' : 'Excluir provedor'}
              </button>
            )}
          </div>
        </div>
      </section>

      {outcome && (outcome.tone === 'success'
        ? <p className="omniroute-step__success" role="status">{outcome.text}</p>
        : <div className="provider-panel__error" role="alert"><p>{outcome.text}</p></div>)}
    </form>
  )
}

function testOutcome(result: CustomProviderTest): Outcome {
  switch (result.status) {
    case 'ok':
      return {
        tone: 'success',
        text: `Conexão funcionando em ${result.base_url}: ${result.model_count} ${result.model_count === 1 ? 'modelo encontrado' : 'modelos encontrados'}.`,
      }
    case 'unauthorized':
      return { tone: 'error', text: `O servidor respondeu, mas recusou a chave de API (HTTP ${result.http_status ?? 401}).` }
    case 'no_catalog':
      return { tone: 'error', text: `O servidor respondeu, mas não lista modelos em ${result.base_url}/models. Confira o caminho da URL. Se ele não oferecer essa lista, salve e adicione os modelos manualmente.` }
    case 'invalid_catalog':
      return { tone: 'error', text: `A resposta de ${result.base_url}/models não é uma lista de modelos no formato da OpenAI. Confira o caminho da URL.` }
    case 'redirected':
      return { tone: 'error', text: `O servidor redirecionou o pedido (HTTP ${result.http_status ?? 301}). Use o endereço final; muitas vezes basta trocar http por https.` }
    case 'timeout':
      return { tone: 'error', text: 'O servidor demorou demais para responder.' }
    case 'tls_error':
      return { tone: 'error', text: 'O certificado https deste servidor não é confiável. Se ele estiver na sua rede, tente com http.' }
    case 'unreachable':
      return { tone: 'error', text: `Nada respondeu em ${result.base_url}. Confira se o servidor está ligado e se o endereço e a porta estão certos.` }
    case 'http_error':
      return { tone: 'error', text: `O servidor respondeu com erro${result.http_status ? ` (HTTP ${result.http_status})` : ''}.` }
  }
}

function requestErrorText(error: unknown): string {
  if (!(error instanceof ApiError)) return 'Não foi possível concluir esta ação agora.'
  if (isAuthenticationError(error)) return 'Sua sessão expirou. Entre novamente para continuar.'
  if (isCsrfAuthorizationError(error)) return 'Sua sessão precisa ser renovada. Reabra o Orin e tente de novo.'
  return apiErrorText(error)
}

function apiErrorText({ category, status }: Pick<ApiError, 'category' | 'status'>): string {
  if (category === 'RATE_LIMITED') return 'Muitas tentativas; aguarde antes de tentar novamente.'
  if (status === 422) return 'O Orin não aceitou estes dados. Confira o nome, a URL e a chave (mínimo de 4 caracteres).'
  return 'Não foi possível concluir esta ação agora.'
}
