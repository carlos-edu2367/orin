import { useState } from 'react'
import { removePlugin, setPluginEnabled, setPluginHooksEnabled, type PluginSummary } from '../../api/plugins'
import type { ApiClient } from '../../api/client'
import { useProtectedSurface } from '../../components/ProtectedSurface'

const STATE_LABEL: Record<PluginSummary['state'], string> = {
  active: 'Ativo',
  disabled: 'Desligado',
  pending_approval: 'Aguardando aprovação',
  rejected: 'Rejeitado',
}

export function PluginCard({ plugin, client, onChanged }: { plugin: PluginSummary; client: ApiClient; onChanged: () => void }) {
  const protectedConsent = useProtectedSurface()
  const [open, setOpen] = useState(false)
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  // W5-R6: a plugin's hooks and language servers are allowed together, so both kinds of consent row are switched here.
  const consentRows = plugin.contributions.filter((item) => item.kind === 'hook' || item.kind === 'lsp')
  const hooksEnabled = consentRows.length > 0 && consentRows.every((item) => item.enabled === true)
  async function toggle() { setBusy(true); try { await setPluginEnabled(client, plugin.plugin_id, plugin.state !== 'active'); onChanged() } finally { setBusy(false) } }
  async function toggleHooks() {
    setBusy(true)
    setFailure(null)
    try { await setPluginHooksEnabled(client, plugin.plugin_id, !hooksEnabled); onChanged() } catch { setFailure('Não foi possível alterar a permissão de hooks.') } finally { setBusy(false) }
  }
  async function remove() { if (!confirm) { setConfirm(true); return }; setBusy(true); try { await removePlugin(client, plugin.plugin_id); onChanged() } finally { setBusy(false) } }
  return <article className="plugin-card" aria-label={plugin.display_name}>
    <header className="plugin-card__head">
      <button type="button" className="plugin-card__toggle" aria-expanded={open} aria-controls={`plugin-${plugin.plugin_id}-details`} onClick={() => setOpen((value) => !value)}>
        <span className="plugin-card__icon" aria-hidden="true">✦</span>
        <span className="plugin-card__identity"><strong>{plugin.display_name}</strong><span>{plugin.author || 'Autor não informado'} <code>v{plugin.version}</code></span></span>
        <span className="plugin-card__chevron" aria-hidden="true">{open ? '−' : '+'}</span>
      </button>
      <span className={`plugin-card__state is-${plugin.state}`}><span aria-hidden="true" />{STATE_LABEL[plugin.state]}</span>
    </header>
    <div className="plugin-card__summary"><span>{plugin.contribution_count} {plugin.contribution_count === 1 ? 'contribuição' : 'contribuições'}</span>{plugin.homepage && <a href={plugin.homepage} target="_blank" rel="noreferrer">Abrir página <span aria-hidden="true">↗</span></a>}</div>
    {plugin.warnings.map((warning) => <p className="plugin-card__warning" role="alert" key={warning}><span aria-hidden="true">!</span>{warning}</p>)}
    {consentRows.length > 0 && (
      <button
        type="button"
        role="switch"
        aria-checked={hooksEnabled}
        aria-label="Permitir execução de hooks"
        className={`plugin-card__hooks-toggle${hooksEnabled ? ' is-active' : ''}`}
        onClick={() => void toggleHooks()}
        disabled={busy || plugin.state === 'pending_approval'}
        {...protectedConsent}
      >
        <span className="plugin-card__hooks-copy">Permitir execução de hooks</span>
        <span className="plugin-card__hooks-pill" aria-hidden="true"><span className="plugin-card__hooks-thumb" /></span>
      </button>
    )}
    {failure && <p className="plugin-card__warning" role="alert"><span aria-hidden="true">!</span>{failure}</p>}
    {open && <div className="plugin-card__body" id={`plugin-${plugin.plugin_id}-details`}><p className="plugin-card__description">{plugin.description || 'Sem descrição disponível para este plugin.'}</p><dl className="plugin-card__facts"><div><dt>Identificador</dt><dd><code>{plugin.plugin_id}</code></dd></div><div><dt>Contribuições</dt><dd>{plugin.contribution_count}</dd></div></dl><div className="plugin-card__actions"><button type="button" className="button button--secondary" onClick={() => void toggle()} disabled={busy || plugin.state === 'pending_approval'}>{busy ? 'Atualizando…' : plugin.state === 'active' ? 'Desligar plugin' : 'Ativar plugin'}</button><button type="button" className="button button--quiet plugin-card__remove" onClick={() => void remove()} disabled={busy}>{confirm ? 'Confirmar remoção' : 'Remover plugin'}</button></div></div>}
  </article>
}
