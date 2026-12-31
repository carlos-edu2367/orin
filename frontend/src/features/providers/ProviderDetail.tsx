import { useEffect, useState, type CSSProperties, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import { readBrowserSessionBootstrap, type BrowserSessionBootstrap } from '../../api/browserSession'
import { isAuthenticationError, isCsrfAuthorizationError } from '../../api/errors'
import { getOrchestrationSettings, updateOrchestrationSettings } from '../../api/orchestrationSettings'
import { isCustomProvider, setProviderKeyCooldownSeconds, type ModelOutputModality, type ProviderName } from '../../api/providers'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import { SettingsDrawer } from '../settings/SettingsDrawer'
import { AnthropicSetup } from './AnthropicSetup'
import { AntigravitySetup } from './AntigravitySetup'
import { CliAccountsPanel } from './CliAccountsPanel'
import { CodexSetup } from './CodexSetup'
import { CustomProviderSetup } from './CustomProviderSetup'
import { NvidiaSetup } from './NvidiaSetup'
import { providerBrand } from './providerBrand'
import { OllamaSetup } from './OllamaSetup'
import { OmniRouteSetup } from './OmniRouteSetup'
import { OpenCodeSetup } from './OpenCodeSetup'
import { ProviderKeyList } from './ProviderKeyList'
import { ProviderModelList } from './ProviderModelList'
import { useProviderKeysState } from './useProviderKeysState'
import { useCustomProviders } from './useProviderNames'
import { useProviderState } from './useProviderState'

export function ProviderDetail({ provider, client, bootstrap, onClose, catalogUnavailable = false }: { provider: ProviderName; client: ApiClient; bootstrap?: BrowserSessionBootstrap; onClose: () => void; /** A custom provider was just saved, but its server did not list any model. */ catalogUnavailable?: boolean }) {
  const protectedSurface = useProtectedSurface()
  const session = bootstrap ?? (typeof document === 'undefined' ? { status: 'missing_csrf' as const } : readBrowserSessionBootstrap(document))
  const state = useProviderState(client, provider, session)
  const keysState = useProviderKeysState(client, provider, session)
  const custom = isCustomProvider(provider)
  const customSaved = useCustomProviders(client).find((item) => item.provider === provider)
  const [catalogMissing, setCatalogMissing] = useState(catalogUnavailable)
  const [cooldownSeconds, setCooldownSeconds] = useState(60)
  const [cooldownError, setCooldownError] = useState(false)
  const [ollamaNumCtx, setOllamaNumCtx] = useState<number | null>(null)
  const [ollamaNumCtxSaving, setOllamaNumCtxSaving] = useState(false)
  const [ollamaNumCtxError, setOllamaNumCtxError] = useState<string | null>(null)
  const [ollamaNumCtxSaved, setOllamaNumCtxSaved] = useState(false)

  useEffect(() => {
    if (provider !== 'ollama') return
    let active = true
    getOrchestrationSettings(client, { prefix: 'context.ollamaNumCtx' })
      .then((report) => {
        if (!active) return
        const item = report.items.find((entry) => entry.path === 'context.ollamaNumCtx')
        const val = item?.value
        setOllamaNumCtx(typeof val === 'number' && Number.isFinite(val) ? Math.round(val) : null)
      })
      .catch(() => undefined)
    return () => {
      active = false
    }
  }, [client, provider])

  async function saveOllamaNumCtx(value: number | null) {
    if (session.status === 'missing_csrf') return
    setOllamaNumCtxSaving(true)
    setOllamaNumCtxError(null)
    setOllamaNumCtxSaved(false)
    try {
      const report = await updateOrchestrationSettings(
        client,
        { 'context.ollamaNumCtx': value },
        { prefix: 'context.ollamaNumCtx' },
      )
      const item = report.items.find((entry) => entry.path === 'context.ollamaNumCtx')
      const savedVal = item?.value
      setOllamaNumCtx(typeof savedVal === 'number' && Number.isFinite(savedVal) ? Math.round(savedVal) : value)
      setOllamaNumCtxSaved(true)
    } catch {
      setOllamaNumCtxError('Não foi possível salvar a janela de contexto do Ollama.')
    } finally {
      setOllamaNumCtxSaving(false)
    }
  }
  // Adopt the saved cooldown during render rather than from an effect: an
  // effect repaints the control once with the default before correcting it.
  const loadedCooldown = state.load.status === 'loaded' ? state.load.state.extra.key_cooldown_seconds : undefined
  const [seenCooldown, setSeenCooldown] = useState(loadedCooldown)
  if (loadedCooldown !== seenCooldown) {
    setSeenCooldown(loadedCooldown)
    if (typeof loadedCooldown === 'number') setCooldownSeconds(loadedCooldown)
  }

  async function saveCooldownSeconds(seconds: number) {
    if (session.status === 'missing_csrf') return
    setCooldownError(false)
    try {
      // Only reflects the new value once the server confirms it: setting
      // this before the request settles left the field showing a value the
      // server never actually received whenever the save failed.
      await setProviderKeyCooldownSeconds(client, provider, seconds)
      setCooldownSeconds(seconds)
    } catch {
      setCooldownError(true)
    }
  }
  const brand = providerBrand(provider)
  const [omniOpen, setOmniOpen] = useState(false)
  const [manualModelId, setManualModelId] = useState('')
  const [manualModality, setManualModality] = useState<ModelOutputModality>('text')
  const title = brand.label
  function onRevoke() {
    if (window.confirm(`Revogar o acesso de ${brand.label}?`)) void state.revoke()
  }
  async function addManualModel(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const modelId = manualModelId.trim()
    if (!modelId) return
    const modalities = manualModality === 'text' ? undefined : [manualModality]
    if (await state.addCustomModel(modelId, modalities)) {
      setManualModelId('')
      setManualModality('text')
    }
  }
  async function onSaveCredential(event: FormEvent<HTMLFormElement>) {
    await state.configure(event)
    if (provider !== 'openai-codex' && provider !== 'google-antigravity') await keysState.reload()
  }
  return <SettingsDrawer title={title} onClose={onClose}>
    <div className="provider-detail__identity"><span className="provider-card__mark" style={{ '--card-accent': brand.accent } as CSSProperties} aria-hidden="true" dangerouslySetInnerHTML={{ __html: brand.mark }} /><div><p className="eyebrow">PROVIDER / CONEXÃO</p><p className="provider-detail__state" role="status">{describeState(state.load)}</p></div></div>
    {custom && customSaved && <CustomProviderSetup
      client={client}
      bootstrap={session}
      saved={customSaved}
      onSaved={(_, catalogOk) => {
        setCatalogMissing(false)
        void Promise.all([state.reload(), keysState.reload(), ...(catalogOk ? [state.loadModels()] : [])])
      }}
      onDeleted={onClose}
    />}
    {custom && !customSaved && state.load.status === 'loaded' && state.load.state.enabled === null && <p role="status">Este provedor não existe mais.</p>}
    {custom && catalogMissing && <div className="provider-panel__error" role="alert"><p>Provedor salvo, mas não foi possível ler os modelos. Use "Testar conexão" para ver o motivo ou adicione os modelos manualmente abaixo.</p></div>}
    {provider === 'omniroute' && <OmniRouteSetup open={omniOpen} installed={state.installed} enabled={state.enabled} apiKey={state.apiKey} baseUrl={state.baseUrl} action={state.action} canRevoke={state.canRevoke} bootstrap={session} connection={state.connection} onOpen={() => setOmniOpen(true)} onInstall={() => void state.install()} onTest={() => void state.testConnection()} onSave={(event) => void onSaveCredential(event)} onRevoke={onRevoke} onApiKeyChange={state.setApiKey} onBaseUrlChange={state.setBaseUrl} onEnabledChange={state.setEnabled} />}
    {provider === 'ollama' && <OllamaSetup mode={state.ollamaMode} enabled={state.enabled} apiKey={state.apiKey} baseUrl={state.baseUrl} action={state.action} canRevoke={state.canRevoke} bootstrap={session} connection={state.connection} numCtx={ollamaNumCtx} numCtxSaving={ollamaNumCtxSaving} numCtxError={ollamaNumCtxError} numCtxSaved={ollamaNumCtxSaved} onSaveNumCtx={saveOllamaNumCtx} onModeChange={(mode) => { state.setOllamaMode(mode); state.setBaseUrl(mode === 'cloud' ? 'https://ollama.com' : 'http://localhost:11434'); state.setApiKey('') }} onTest={() => void state.testConnection()} onSave={(event) => void onSaveCredential(event)} onRevoke={onRevoke} onApiKeyChange={state.setApiKey} onBaseUrlChange={state.setBaseUrl} onEnabledChange={state.setEnabled} />}
    {provider === 'opencode' && <OpenCodeSetup mode={state.opencodeMode} enabled={state.enabled} apiKey={state.apiKey} baseUrl={state.baseUrl} action={state.action} canRevoke={state.canRevoke} bootstrap={session} connection={state.connection} onModeChange={(mode) => { state.setOpencodeMode(mode); state.setBaseUrl(mode === 'cloud' ? 'https://opencode.ai/zen/v1' : 'http://127.0.0.1:18446'); state.setApiKey('') }} onTest={() => void state.testConnection()} onSave={(event) => void onSaveCredential(event)} onRevoke={onRevoke} onApiKeyChange={state.setApiKey} onBaseUrlChange={state.setBaseUrl} onEnabledChange={state.setEnabled} />}
    {provider === 'anthropic' && <AnthropicSetup client={client} mode={state.anthropicMode} enabled={state.enabled} apiKey={state.apiKey} baseUrl={state.baseUrl} action={state.action} canRevoke={state.canRevoke} bootstrap={session} connection={state.connection} onModeChange={(mode) => { state.setAnthropicMode(mode); state.setBaseUrl(mode === 'cloud' ? 'https://api.anthropic.com' : 'http://127.0.0.1:18447'); state.setApiKey('') }} onTest={() => void state.testConnection()} onSave={(event) => void onSaveCredential(event)} onRevoke={onRevoke} onApiKeyChange={state.setApiKey} onBaseUrlChange={state.setBaseUrl} onEnabledChange={state.setEnabled} />}
    {provider === 'nvidia' && <NvidiaSetup mode={state.nvidiaMode} enabled={state.enabled} apiKey={state.apiKey} baseUrl={state.baseUrl} action={state.action} canRevoke={state.canRevoke} bootstrap={session} connection={state.connection} testResult={state.nvidiaTestResult} onModeChange={(mode) => { state.setNvidiaMode(mode); state.setBaseUrl(mode === 'cloud' ? 'https://integrate.api.nvidia.com/v1' : 'http://localhost:8000/v1'); state.setApiKey('') }} onTest={() => void state.testConnection()} onSave={(event) => void onSaveCredential(event)} onRevoke={onRevoke} onApiKeyChange={state.setApiKey} onBaseUrlChange={state.setBaseUrl} onEnabledChange={state.setEnabled} />}
    {provider === 'openai-codex' && <CodexSetup client={client} enabled={state.enabled} action={state.action} canRevoke={state.canRevoke} bootstrap={session} onSave={(event) => void onSaveCredential(event)} onRevoke={onRevoke} onEnabledChange={state.setEnabled} />}
    {provider === 'google-antigravity' && (
      <>
        <AntigravitySetup client={client} enabled={state.enabled} riskAcknowledged={state.riskAcknowledged} action={state.action} canRevoke={state.canRevoke} bootstrap={session} onSave={(event) => void onSaveCredential(event)} onRevoke={onRevoke} onEnabledChange={state.setEnabled} onRiskAcknowledgedChange={state.setRiskAcknowledged} />
        <details className="provider-advanced-disclosure" data-testid="provider-cli-accounts-disclosure">
          <summary>Opções avançadas: múltiplas contas, proxy e acesso remoto</summary>
          <CliAccountsPanel client={client} provider="google-antigravity" disabled={session.status === 'missing_csrf'} />
        </details>
      </>
    )}
    {!custom && provider !== 'omniroute' && provider !== 'ollama' && provider !== 'opencode' && provider !== 'anthropic' && provider !== 'nvidia' && provider !== 'openai-codex' && provider !== 'google-antigravity' && <form className="provider-panel__form" onSubmit={(event) => void onSaveCredential(event)} {...protectedSurface}><div className="provider-form__intro"><p className="eyebrow">CREDENCIAL DE ACESSO</p><p>A chave é write-only e nunca é reexibida depois de salva.</p></div><div className="provider-panel__field"><label htmlFor={`${provider}-detail-api-key`}>Chave de API</label><input id={`${provider}-detail-api-key`} type="password" autoComplete="off" value={state.apiKey} onChange={(event) => state.setApiKey(event.target.value)} placeholder="Inserir uma nova chave" /></div><label className="provider-panel__toggle"><input type="checkbox" checked={state.enabled} onChange={(event) => state.setEnabled(event.target.checked)} /><span><strong>Disponibilizar para os agentes</strong><small>Permite usar este provider em novas conversas.</small></span></label><div className="provider-panel__actions"><button type="submit" className="button button--primary" disabled={state.action.pending || !state.apiKey || session.status === 'missing_csrf'}>Salvar</button><button type="button" className="button button--secondary button--danger" disabled={state.action.pending || !state.canRevoke || session.status === 'missing_csrf'} onClick={onRevoke}>Revogar acesso</button><button type="button" className="button button--secondary" disabled={state.action.pending || !state.canRevoke || session.status === 'missing_csrf'} onClick={() => void state.refreshModels()}>Atualizar catálogo</button></div></form>}
    {provider !== 'openai-codex' && provider !== 'google-antigravity' && <ProviderKeyList
      keys={keysState.keys}
      pending={keysState.action.pending}
      cooldownSeconds={cooldownSeconds}
      onAdd={async (apiKey, label) => {
        const added = await keysState.add(apiKey, label)
        if (added && !state.canRevoke) await state.reload()
        return added
      }}
      onRename={(keyId, label) => void keysState.rename(keyId, label)}
      onRemove={(keyId) => void keysState.remove(keyId)}
      onMoveUp={(keyId) => void keysState.moveUp(keyId)}
      onMoveDown={(keyId) => void keysState.moveDown(keyId)}
      onCooldownSecondsChange={(seconds) => void saveCooldownSeconds(seconds)}
      onActivate={(keyId) => void keysState.activate(keyId)}
    />}

    {cooldownError && <p role="alert">Não foi possível salvar o tempo de cooldown.</p>}

    {state.canRevoke && <section className="provider-panel__catalog" aria-label={`Modelos de ${title}`}><div className="provider-panel__section-heading"><div><p className="eyebrow">CATÁLOGO</p><h3>Modelos disponíveis</h3></div><span>Atualizado sob demanda</span></div><div className="provider-panel__catalog-actions">{(custom || provider === 'omniroute' || provider === 'ollama' || provider === 'opencode' || provider === 'nvidia' || provider === 'anthropic' || provider === 'openai-codex' || provider === 'google-antigravity') && <button type="button" className="button button--secondary" disabled={state.action.pending || session.status === 'missing_csrf'} onClick={() => void state.refreshModels()}>{state.action.pending && state.action.kind === 'refresh' ? 'Atualizando…' : 'Atualizar catálogo'}</button>}<button type="button" className="button button--secondary" onClick={() => void state.loadModels()} disabled={state.catalogLoading}>{state.catalogLoading ? 'Carregando modelos' : 'Ver modelos autorizados'}</button></div>{provider !== 'openai-codex' && provider !== 'google-antigravity' && <form className="provider-panel__custom-model" onSubmit={(event) => void addManualModel(event)}><label htmlFor={`${provider}-custom-model`}>Adicionar modelo manualmente<input id={`${provider}-custom-model`} value={manualModelId} onChange={(event) => setManualModelId(event.target.value)} placeholder="Ex.: deepseek-v4-flash" /></label><label htmlFor={`${provider}-custom-model-modality`}>Tipo de saída do modelo<select id={`${provider}-custom-model-modality`} aria-label="Tipo de saída do modelo" value={manualModality} onChange={(event) => setManualModality(event.target.value as ModelOutputModality)}><option value="text">Texto / Chat</option><option value="image">Imagem</option><option value="audio">Áudio</option><option value="video">Vídeo</option></select></label><button type="submit" className="button button--secondary" disabled={state.action.pending || !manualModelId.trim() || session.status === 'missing_csrf'}>Adicionar modelo</button></form>}<ProviderModelList provider={provider} models={state.models} disabled={state.action.pending || session.status === 'missing_csrf'} onToggleFavorite={(model) => void state.setFavorite(model)} onRemoveCustom={(modelId) => void state.removeCustomModel(modelId)} />{state.catalog.error && <p role="alert">Não foi possível carregar o catálogo.</p>}{state.catalog.loaded && !state.catalog.error && state.models.length === 0 && <p role="status">Nenhum modelo no catálogo. Use "Atualizar catálogo" para buscá-los do provider.</p>}</section>}
    {state.action.error && <div className="provider-panel__error" role="alert"><div><strong>Não foi possível concluir a ação</strong><p>{custom && state.action.kind === 'refresh' && state.action.error.status >= 500 ? 'O servidor não respondeu com a lista de modelos. Use "Testar conexão" para ver o motivo. Os modelos já conhecidos continuam disponíveis.' : providerErrorMessage(state.action.error)}{state.action.error.retryAfter !== null && ` Tente novamente em ${state.action.error.retryAfter}s.`}</p></div></div>}
  </SettingsDrawer>
}

function providerErrorMessage(error: { status: number; category: string; messageKey: string }): string {
  if (isAuthenticationError(error)) return 'Sua sessão expirou. Entre novamente para salvar a chave.'
  if (isCsrfAuthorizationError(error)) return 'Atualize a página para renovar sua sessão.'
  if (error.category === 'RATE_LIMITED') return 'Muitas tentativas; aguarde antes de tentar novamente.'
  if (error.status >= 500) return 'O provider não está disponível no momento.'
  return 'Não foi possível concluir esta ação agora.'
}

function describeState(load: ReturnType<typeof useProviderState>['load']): string {
  if (load.status === 'loading') return 'Carregando estado…'
  if (load.status === 'unavailable') return 'Estado indisponível no momento'
  if (load.state.enabled === null) return 'Não configurado'
  return load.state.enabled ? 'Habilitado' : 'Desabilitado'
}
