import { useState } from 'react'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { FULL_AUTONOMY_LABEL } from '../../api/codeMode'
import {
  runPermissionBacktest,
  simulatePermissionWhatIf,
  type BacktestResult,
  type CandidateRules,
  type WhatIfResult,
} from '../../api/activity'
import { humanizeToolName } from '../../lib/toolHumanizer'

export interface PermissionsSimulatorPanelProps {
  client?: ApiClient
  conversationId?: string | null
  onSaveCandidateRule?: (kind: 'allow' | 'ask' | 'deny', rule: string) => void | Promise<void>
}

export function PermissionsSimulatorPanel({
  client,
  conversationId,
  onSaveCandidateRule,
}: PermissionsSimulatorPanelProps) {
  const apiClient = client ?? createBrowserApiClient()
  const [toolName, setToolName] = useState('run_command')
  const [argumentsJson, setArgumentsJson] = useState('{"command": "git status"}')
  const [mode, setMode] = useState('ask_permissions')
  const [initiatorKind, setInitiatorKind] = useState<
    'person' | 'schedule' | 'subagent' | 'channel' | 'webhook' | 'mcp'
  >('person')
  const [turnTainted, setTurnTainted] = useState(false)
  const [taintPolicy, setTaintPolicy] = useState<'audit' | 'enforce' | 'off'>('audit')
  const [candidateKind, setCandidateKind] = useState<'allow' | 'ask' | 'deny'>('allow')
  const [candidateRule, setCandidateRule] = useState('')
  const [days, setDays] = useState(30)

  const [whatIfResult, setWhatIfResult] = useState<WhatIfResult | null>(null)
  const [backtestResult, setBacktestResult] = useState<BacktestResult | null>(null)
  const [busy, setBusy] = useState<'what-if' | 'backtest' | null>(null)
  const [error, setError] = useState<string | null>(null)

  function buildCandidateRules(): CandidateRules | undefined {
    const trimmed = candidateRule.trim()
    if (!trimmed) return undefined
    return { [candidateKind]: [trimmed] }
  }

  async function handleSimulate() {
    setError(null)
    let parsedArgs: Record<string, unknown> = {}
    if (argumentsJson.trim()) {
      try {
        const parsed = JSON.parse(argumentsJson)
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          setError('Os argumentos devem ser um objeto JSON válido.')
          return
        }
        parsedArgs = parsed as Record<string, unknown>
      } catch {
        setError('JSON de argumentos inválido.')
        return
      }
    }
    setBusy('what-if')
    try {
      const result = await simulatePermissionWhatIf(apiClient, {
        conversation_id: conversationId ?? undefined,
        tool_name: toolName.trim(),
        arguments: parsedArgs,
        mode,
        initiator_kind: initiatorKind,
        turn_tainted: turnTainted,
        taint_policy: taintPolicy,
        candidate_rules: buildCandidateRules(),
      })
      setWhatIfResult(result)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Falha ao simular permissão.')
    } finally {
      setBusy(null)
    }
  }

  async function handleBacktest() {
    setError(null)
    const rules = buildCandidateRules()
    if (!rules) {
      setError('Informe uma regra candidata antes de rodar o backtest.')
      return
    }
    setBusy('backtest')
    try {
      const result = await runPermissionBacktest(apiClient, {
        conversation_id: conversationId ?? undefined,
        candidate_rules: rules,
        days,
      })
      setBacktestResult(result)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Falha ao executar backtest.')
    } finally {
      setBusy(null)
    }
  }

  return (
    <section
      className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-raised)] p-4 space-y-4"
      data-testid="permissions-simulator-panel"
    >
      <header className="space-y-1">
        <h3 className="text-sm font-semibold text-[var(--text-primary)]">
          Simulador de Permissões e Backtest (30 dias)
        </h3>
        <p className="text-xs text-[var(--text-secondary)]">
          Teste determinístico sem efeitos colaterais e sem LLM. Avalie uma regra contra tentativas
          reais antes de salvar.
        </p>
      </header>

      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className="flex flex-col gap-1 text-xs">
          <span>Ferramenta</span>
          <input
            type="text"
            value={toolName}
            onChange={(e) => setToolName(e.target.value)}
            data-testid="simulator-tool-input"
            className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2 py-1 text-xs"
          />
        </label>

        <label className="flex flex-col gap-1 text-xs">
          <span>Modo de permissão</span>
          <select
            value={mode}
            onChange={(e) => setMode(e.target.value)}
            data-testid="simulator-mode-select"
            className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2 py-1 text-xs"
          >
            <option value="ask_permissions">Perguntar antes (padrão)</option>
            <option value="accept_edits">Aceitar edições</option>
            <option value="plan_mode">Modo plano</option>
            <option value="dont_ask">Não perguntar (negar)</option>
            <option value="full_autonomy">{FULL_AUTONOMY_LABEL}</option>
          </select>
        </label>

        <label className="flex flex-col gap-1 text-xs">
          <span>Origem (initiator_kind)</span>
          <select
            value={initiatorKind}
            onChange={(e) =>
              setInitiatorKind(
                e.target.value as
                  | 'person'
                  | 'schedule'
                  | 'subagent'
                  | 'channel'
                  | 'webhook'
                  | 'mcp',
              )
            }
            data-testid="simulator-initiator-select"
            className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2 py-1 text-xs"
          >
            <option value="person">Pessoa</option>
            <option value="schedule">Agenda</option>
            <option value="subagent">Subagente</option>
            <option value="channel">Canal (Discord/etc.)</option>
            <option value="webhook">Webhook</option>
            <option value="mcp">MCP</option>
          </select>
        </label>

        <label className="flex flex-col gap-1 text-xs">
          <span>Política de taint</span>
          <select
            value={taintPolicy}
            onChange={(e) => setTaintPolicy(e.target.value as 'audit' | 'enforce' | 'off')}
            data-testid="simulator-taint-policy-select"
            className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2 py-1 text-xs"
          >
            <option value="audit">Auditar</option>
            <option value="enforce">Enforce</option>
            <option value="off">Desativado</option>
          </select>
        </label>
      </div>

      <label className="flex items-center gap-2 text-xs">
        <input
          type="checkbox"
          checked={turnTainted}
          onChange={(e) => setTurnTainted(e.target.checked)}
          data-testid="simulator-tainted-checkbox"
        />
        <span>Simular turno com conteúdo externo não confiável (tainted)</span>
      </label>

      <label className="flex flex-col gap-1 text-xs">
        <span>Argumentos (JSON)</span>
        <textarea
          rows={2}
          value={argumentsJson}
          onChange={(e) => setArgumentsJson(e.target.value)}
          data-testid="simulator-args-input"
          className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2 py-1 font-mono text-xs"
        />
      </label>

      <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
        <label className="flex flex-col gap-1 text-xs">
          <span>Tipo da regra candidata</span>
          <select
            value={candidateKind}
            onChange={(e) => setCandidateKind(e.target.value as 'allow' | 'ask' | 'deny')}
            data-testid="simulator-candidate-kind"
            className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2 py-1 text-xs"
          >
            <option value="allow">Permitir (allow)</option>
            <option value="ask">Perguntar (ask)</option>
            <option value="deny">Negar (deny)</option>
          </select>
        </label>
        <label className="flex flex-col gap-1 text-xs sm:col-span-2">
          <span>Regra candidata (opcional para what-if, obrigatória no backtest)</span>
          <input
            type="text"
            placeholder="Ex.: Bash(git status)"
            value={candidateRule}
            onChange={(e) => setCandidateRule(e.target.value)}
            data-testid="simulator-candidate-rule"
            className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2 py-1 font-mono text-xs"
          />
        </label>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          onClick={() => void handleSimulate()}
          disabled={busy !== null || !toolName.trim()}
          data-testid="simulator-run-whatif"
          className="rounded bg-[var(--accent-primary)] px-3 py-1.5 text-xs font-medium text-white disabled:opacity-50"
        >
          {busy === 'what-if' ? 'Simulando...' : 'Simular decisão'}
        </button>

        <label className="flex items-center gap-1 text-xs">
          <span>Janela:</span>
          <input
            type="number"
            min={1}
            max={90}
            value={days}
            onChange={(e) => setDays(Math.max(1, Math.min(90, Number(e.target.value) || 30)))}
            data-testid="simulator-days-input"
            className="w-16 rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] px-2 py-1 text-xs"
          />
          <span>dias</span>
        </label>

        <button
          type="button"
          onClick={() => void handleBacktest()}
          disabled={busy !== null}
          data-testid="simulator-run-backtest"
          className="rounded border border-[var(--border-subtle)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] disabled:opacity-50"
        >
          {busy === 'backtest' ? 'Testando histórico...' : 'Rodar backtest'}
        </button>

        {onSaveCandidateRule && candidateRule.trim() && (
          <button
            type="button"
            onClick={() => void onSaveCandidateRule(candidateKind, candidateRule.trim())}
            data-testid="simulator-save-rule"
            className="rounded border border-[var(--border-strong)] px-3 py-1.5 text-xs font-medium text-[var(--accent-primary)]"
          >
            Salvar regra
          </button>
        )}
      </div>

      {error && (
        <p role="alert" className="text-xs text-[var(--status-error)]" data-testid="simulator-error">
          {error}
        </p>
      )}

      {whatIfResult && (
        <div
          className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] p-3 text-xs space-y-1"
          data-testid="simulator-whatif-result"
        >
          <div className="font-semibold">
            Resultado: <span data-testid="simulator-whatif-behavior">{whatIfResult.behavior}</span>{' '}
            — {whatIfResult.person_label}
          </div>
          <div>
            Camada: <code>{whatIfResult.layer || '—'}</code>
            {whatIfResult.matched_rule && (
              <>
                {' '}
                · Regra: <code>{whatIfResult.matched_rule}</code>
              </>
            )}
            {whatIfResult.rule_source && <> · Origem: {whatIfResult.rule_source}</>}
          </div>
          {whatIfResult.reason && (
            <div className="text-[var(--text-secondary)]">{whatIfResult.reason}</div>
          )}
          {whatIfResult.taint_hardened && (
            <div className="text-[var(--status-warning)]">Endurecido pela política de taint do turno.</div>
          )}
        </div>
      )}

      {backtestResult && (
        <div
          className="rounded border border-[var(--border-subtle)] bg-[var(--surface-base)] p-3 text-xs space-y-2"
          data-testid="simulator-backtest-result"
        >
          <div className="font-semibold">
            Backtest ({backtestResult.total_evaluated} tentativas avaliadas)
          </div>
          <div className="flex flex-wrap gap-3">
            <span data-testid="backtest-newly-allowed">
              Passam a permitir: <strong>{backtestResult.newly_allowed}</strong>
            </span>
            <span data-testid="backtest-newly-asked">
              Passam a perguntar: <strong>{backtestResult.newly_asked}</strong>
            </span>
            <span data-testid="backtest-newly-denied">
              Passam a negar: <strong>{backtestResult.newly_denied}</strong>
            </span>
            <span data-testid="backtest-unchanged">
              Inalteradas: <strong>{backtestResult.unchanged}</strong>
            </span>
          </div>
          {backtestResult.changes.length > 0 && (
            <ul className="space-y-1 pt-1">
              {backtestResult.changes.map((change, idx) => (
                <li
                  key={change.event_id ?? `${change.tool_name}-${idx}`}
                  className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-subtle)] pt-1"
                >
                  <span>
                    {humanizeToolName(change.tool_name)} ({change.initiator_kind})
                  </span>
                  <span>
                    <code>{change.before}</code> → <code>{change.after}</code>
                  </span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  )
}
