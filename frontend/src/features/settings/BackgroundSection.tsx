import { useEffect, useState } from 'react'
import { ApiClient, createBrowserApiClient } from '../../api/client'
import { getAutostart, setAutostart, type AutostartStatus } from '../../api/autostart'
import {
  getOrchestrationSettings,
  updateOrchestrationSettings,
  type OrchestrationSettingItem,
} from '../../api/orchestrationSettings'
import { useSession } from '../../app/useSession'
import {
  loadLiveVoicePrefs,
  onLiveVoicePrefsChange,
  saveLiveVoicePrefs,
  type LiveVoicePrefs,
} from '../conversations/live/liveVoicePrefs'
import { SettingsSection } from './SettingsSection'

type CloseBehavior = 'ask' | 'background' | 'quit'

const LOW_PRIORITY_PATH = 'performance.lowPriority.enabled'
const PERFORMANCE_GROUP = 'performance'

const CLOSE_CHOICES: ReadonlyArray<{ value: CloseBehavior; label: string; hint: string }> = [
  { value: 'ask', label: 'Perguntar', hint: 'Mostra a pergunta toda vez que você fecha a janela.' },
  { value: 'background', label: 'Manter em segundo plano', hint: 'A janela some, o Orin continua rodando e as tarefas agendadas seguem.' },
  { value: 'quit', label: 'Fechar o Orin', hint: 'Encerra tudo, inclusive as tarefas agendadas.' },
]

function findLowPriority(items: OrchestrationSettingItem[]): OrchestrationSettingItem | null {
  return items.find((item) => item.path === LOW_PRIORITY_PATH) ?? null
}

/**
 * Scheduled conversations only run while Orin does. This is where the person
 * decides what closing the window means, and whether Orin starts by itself,
 * windowless, when the computer is turned on.
 */
export function BackgroundSection({ client: providedClient }: { client?: ApiClient }) {
  const [client] = useState(() => providedClient ?? createBrowserApiClient())
  const { capabilities } = useSession()
  const desktop = typeof window !== 'undefined' ? window.orinDesktop : undefined
  const [autostart, setAutostartState] = useState<AutostartStatus | null>(null)
  const [closeBehavior, setCloseBehavior] = useState<CloseBehavior | null>(null)
  const [lowPriority, setLowPriority] = useState<OrchestrationSettingItem | null>(null)
  const [voicePrefs, setVoicePrefs] = useState<LiveVoicePrefs>(() => loadLiveVoicePrefs())
  const [error, setError] = useState(false)
  const [saving, setSaving] = useState(false)

  useEffect(() => onLiveVoicePrefsChange(setVoicePrefs), [])

  useEffect(() => {
    let active = true
    getAutostart(client).then((value) => { if (active) setAutostartState(value) }).catch(() => { if (active) setError(true) })
    // Without the settings API (a server that has no folders of its own) the row simply is not there.
    getOrchestrationSettings(client, { group: PERFORMANCE_GROUP })
      .then((report) => { if (active) setLowPriority(findLowPriority(report.items)) })
      .catch(() => undefined)
    desktop?.getPreferences?.().then((value) => { if (active && value) setCloseBehavior(value.closeBehavior) }).catch(() => undefined)
    return () => { active = false }
  }, [client, desktop])

  async function toggleAutostart(enabled: boolean) {
    setSaving(true)
    setError(false)
    try { setAutostartState(await setAutostart(client, enabled)) } catch { setError(true) } finally { setSaving(false) }
  }

  async function toggleLowPriority(enabled: boolean) {
    setSaving(true)
    setError(false)
    try {
      const report = await updateOrchestrationSettings(client, { [LOW_PRIORITY_PATH]: enabled }, { group: PERFORMANCE_GROUP })
      setLowPriority(findLowPriority(report.items))
    } catch { setError(true) } finally { setSaving(false) }
  }

  async function chooseClose(value: CloseBehavior) {
    setCloseBehavior(value)
    try {
      const saved = await desktop?.setPreferences?.({ closeBehavior: value })
      if (saved) setCloseBehavior(saved.closeBehavior)
    } catch { setError(true) }
  }

  const canChange = capabilities.ui_updater
  return (
    <SettingsSection
      eyebrow="SISTEMA / SEGUNDO PLANO"
      title="Segundo plano"
      lede="Iniciar com o computador, prioridade dos agentes e o que acontece ao fechar a janela."
    >
      <section className="installation-status background-settings" aria-labelledby="background-title">
        <div className="installation-status__heading">
          <div><p className="eyebrow">TAREFAS AGENDADAS</p><h2 id="background-title">Segundo plano</h2></div>
        </div>
        <p className="background-settings__lede">Conversas agendadas só rodam enquanto o Orin está ligado. Deixe-o em segundo plano para que elas aconteçam sem uma janela aberta no seu caminho.</p>
        {error && <p role="alert">Não foi possível salvar essa configuração. Tente de novo.</p>}

        {autostart?.supported ? (
          <label className="background-settings__row">
            <input
              type="checkbox"
              checked={autostart.enabled}
              disabled={saving || !canChange}
              onChange={(event) => void toggleAutostart(event.target.checked)}
            />
            <span>
              <strong>Iniciar o Orin em segundo plano ao ligar o computador</strong>
              <small>Abre sem janela, só com o ícone na bandeja do sistema. Use o ícone para abrir o Orin quando quiser.</small>
            </span>
          </label>
        ) : autostart ? (
          <p className="installation-status__managed">Iniciar com o computador está disponível no Orin instalado pelo instalador.</p>
        ) : null}

        {lowPriority && (
          <label className="background-settings__row">
            <input
              type="checkbox"
              data-testid="low-priority-toggle"
              checked={lowPriority.value === true}
              disabled={saving || lowPriority.locked}
              onChange={(event) => void toggleLowPriority(event.target.checked)}
            />
            <span>
              <strong>Ativar baixa prioridade</strong>
              <small>Tudo o que os agentes fazem e rodam usa só o processador que sobra. Seu jogo ou programa passa na frente, e tarefas pesadas podem demorar mais. Vale na hora, até para o que já está rodando.</small>
            </span>
          </label>
        )}

        {desktop?.getPreferences && closeBehavior && (
          <fieldset className="background-settings__group">
            <legend>Ao fechar a janela do Orin</legend>
            {CLOSE_CHOICES.map((choice) => (
              <label key={choice.value} className="background-settings__row">
                <input type="radio" name="close-behavior" value={choice.value} checked={closeBehavior === choice.value} onChange={() => void chooseClose(choice.value)} />
                <span><strong>{choice.label}</strong><small>{choice.hint}</small></span>
              </label>
            ))}
          </fieldset>
        )}

        <label className="background-settings__row">
          <input
            type="checkbox"
            data-testid="background-wake-word-toggle"
            checked={voicePrefs.wakeWordEnabled}
            onChange={(event) => {
              const next = { ...voicePrefs, wakeWordEnabled: event.target.checked }
              setVoicePrefs(next)
              saveLiveVoicePrefs(next)
            }}
          />
          <span>
            <strong>Acordar com a palavra de ativação “Orin”</strong>
            <small>Quando o Orin está em segundo plano ou fora do modo Live, falar “Orin” (ou “Oi Orin”) abre direto no modo Live do Orin Friend.</small>
          </span>
        </label>
      </section>
    </SettingsSection>
  )
}
