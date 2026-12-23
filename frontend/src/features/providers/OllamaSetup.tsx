import { useState, type FormEvent } from 'react'
import type { BrowserSessionBootstrap } from '../../api/browserSession'
import { OLLAMA_NUM_CTX_PRESETS, validateOllamaNumCtx } from '../../api/contextWindows'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import type { ProviderActionState } from './useProviderState'

function formatPresetLabel(tokens: number): string {
  return `${Math.round(tokens / 1024)}k`
}

export function OllamaSetup({
  mode,
  enabled,
  apiKey,
  baseUrl,
  action,
  canRevoke,
  bootstrap,
  connection,
  numCtx = null,
  numCtxSaving = false,
  numCtxError = null,
  numCtxSaved = false,
  onSaveNumCtx,
  onModeChange,
  onTest,
  onSave,
  onRevoke,
  onApiKeyChange,
  onBaseUrlChange,
  onEnabledChange,
}: {
  mode: 'local' | 'cloud'
  enabled: boolean
  apiKey: string
  baseUrl: string
  action: ProviderActionState
  canRevoke: boolean
  bootstrap: BrowserSessionBootstrap
  connection: { connected: boolean; models: number | null } | null
  numCtx?: number | null
  numCtxSaving?: boolean
  numCtxError?: string | null
  numCtxSaved?: boolean
  onSaveNumCtx?: (value: number | null) => Promise<void> | void
  onModeChange: (mode: 'local' | 'cloud') => void
  onTest: () => void
  onSave: (event: FormEvent<HTMLFormElement>) => void
  onRevoke: () => void
  onApiKeyChange: (value: string) => void
  onBaseUrlChange: (value: string) => void
  onEnabledChange: (value: boolean) => void
}) {
  const cloud = mode === 'cloud'
  const unavailable = bootstrap.status === 'missing_csrf'
  const [seenNumCtx, setSeenNumCtx] = useState<number | null>(numCtx)
  const protectedSurface = useProtectedSurface()
  const [numCtxDraft, setNumCtxDraft] = useState<string>(numCtx !== null ? String(numCtx) : '')
  const [localCtxError, setLocalCtxError] = useState<string | null>(null)
  if (numCtx !== seenNumCtx) {
    setSeenNumCtx(numCtx)
    setNumCtxDraft(numCtx !== null ? String(numCtx) : '')
  }

  function applyNumCtx(raw: string) {
    if (!onSaveNumCtx || unavailable || numCtxSaving) return
    const { value, error } = validateOllamaNumCtx(raw)
    if (error) {
      setLocalCtxError(error)
      return
    }
    setLocalCtxError(null)
    void onSaveNumCtx(value)
  }

  function selectPreset(preset: number | null) {
    if (!onSaveNumCtx || unavailable || numCtxSaving) return
    setLocalCtxError(null)
    setNumCtxDraft(preset === null ? '' : String(preset))
    void onSaveNumCtx(preset)
  }

  const effectiveCtxError = localCtxError ?? numCtxError

  return <form className="ollama-flow" onSubmit={onSave} {...protectedSurface}>
    <section className="ollama-flow__overview">
      <div className="ollama-flow__overview-copy">
        <p className="ollama-flow__kicker">CONEXÃO OLLAMA</p>
        <h3>Escolha onde o Ollama está rodando</h3>
        <p>Use um servidor local para manter tudo no dispositivo ou conecte sua conta do Ollama Cloud para acessar modelos hospedados.</p>
      </div>
      <span className="ollama-flow__status" role="status">{cloud ? 'Ollama Cloud' : 'Servidor local'}</span>
    </section>
    <section className="ollama-flow__connection" aria-labelledby="ollama-connection-title">
      <div className="ollama-flow__section-heading">
        <div><p className="ollama-flow__kicker">ENDPOINT E ACESSO</p><h3 id="ollama-connection-title">Configuração de conexão</h3></div>
        <span>{cloud ? 'URL + chave de API' : 'Somente URL'}</span>
      </div>
      <div className="ollama-flow__mode-field">
        <span className="ollama-flow__field-label">Ambiente</span>
        <div className="ollama-flow__modes" role="radiogroup" aria-label="Modo do Ollama"><button type="button" role="radio" aria-checked={!cloud} className={!cloud ? 'chip is-selected' : 'chip'} onClick={() => onModeChange('local')}>Local</button><button type="button" role="radio" aria-checked={cloud} className={cloud ? 'chip is-selected' : 'chip'} onClick={() => onModeChange('cloud')}>Cloud</button></div>
      </div>
      <div className="ollama-flow__fields">
        <div className="ollama-flow__field"><label htmlFor="ollama-base-url">URL do servidor</label><input id="ollama-base-url" type="url" value={baseUrl} onChange={(event) => onBaseUrlChange(event.target.value)} /><small>{cloud ? 'Endpoint oficial do Ollama Cloud.' : 'Endereço do Ollama em execução neste dispositivo.'}</small></div>
        {cloud && <div className="ollama-flow__field"><label htmlFor="ollama-api-key">Chave de API</label><input id="ollama-api-key" type="password" autoComplete="off" value={apiKey} onChange={(event) => onApiKeyChange(event.target.value)} placeholder="Cole uma nova chave" /><small>A chave é usada somente para salvar e testar a conexão.</small></div>}
      </div>
      {onSaveNumCtx && <div className="ollama-flow__field ollama-flow__context" data-testid="ollama-num-ctx-section">
        <label htmlFor="ollama-num-ctx">Janela de contexto (num_ctx)</label>
        <div className="ollama-flow__modes ollama-flow__context-presets" role="group" aria-label="Predefinições de contexto do Ollama">
          <button type="button" className={numCtx === null ? 'chip is-selected' : 'chip'} disabled={unavailable || numCtxSaving} onClick={() => selectPreset(null)}>Auto (32k)</button>
          {OLLAMA_NUM_CTX_PRESETS.map((preset) => (
            <button key={preset} type="button" className={numCtx === preset ? 'chip is-selected' : 'chip'} disabled={unavailable || numCtxSaving} onClick={() => selectPreset(preset)}>{formatPresetLabel(preset)}</button>
          ))}
        </div>
        <div className="ollama-flow__context-input-row">
          <input id="ollama-num-ctx" type="text" inputMode="numeric" value={numCtxDraft} onChange={(event) => { setLocalCtxError(null); setNumCtxDraft(event.target.value) }} placeholder="Automático (32768)" disabled={unavailable || numCtxSaving} />
          <button type="button" className="button button--secondary" disabled={unavailable || numCtxSaving} onClick={() => applyNumCtx(numCtxDraft)}>{numCtxSaving ? 'Salvando…' : 'Aplicar contexto'}</button>
        </div>
        <small>Define quantos tokens o Ollama aloca em VRAM (4.096 a 262.144). Valores menores (16k–32k) evitam lentidão e timeout em GPUs de 8 GB.</small>
        {effectiveCtxError && <p className="ollama-flow__context-error" role="alert">{effectiveCtxError}</p>}
        {numCtxSaved && !effectiveCtxError && <p className="ollama-flow__context-saved" role="status">Janela de contexto atualizada.</p>}
      </div>}
      <div className="ollama-flow__footer">
        <label className="provider-panel__toggle"><input type="checkbox" checked={enabled} onChange={(event) => onEnabledChange(event.target.checked)} /><span><strong>Disponibilizar para os agentes</strong><small>Permite selecionar este provider em novas conversas.</small></span></label>
        <div className="ollama-flow__actions"><button type="button" className="button button--secondary" disabled={action.pending || unavailable} onClick={onTest}>{action.kind === 'test' ? 'Testando conexão…' : 'Testar conexão'}</button><button type="submit" className="button button--primary" disabled={action.pending || unavailable || (cloud && !apiKey)}>{action.kind === 'configure' ? 'Salvando…' : 'Salvar e ativar'}</button><button type="button" className="button button--secondary button--danger" disabled={action.pending || !canRevoke || unavailable} onClick={onRevoke}>Desativar acesso</button></div>
      </div>
    </section>
    {connection?.connected && <p className="omniroute-step__success" role="status">Conexão pronta{connection.models === null ? '' : ` · ${connection.models} modelos disponíveis`}.</p>}
  </form>
}
