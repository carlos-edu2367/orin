import { useCallback, useEffect, useRef, useState, type FormEvent } from 'react'
import type { ApiClient } from '../../api/client'
import { clearGoal, getGoal, resumeGoal, startGoal, type GoalStatus } from '../../api/pipelines'
import { nextAttemptText, stopReasonText } from './format'
import { GOAL_MIN_TOKENS, goalErrorText, goalTokensText } from './pipelineCommands'
import { setVisibleInterval } from '../../lib/visibleInterval'
import { notifyConversationsUpdated } from '../sessions/sessionStore'
import './pipelines.css'

const POLL_MS = 10_000
const DISMISS_KEY_PREFIX = 'orin.goalBanner.dismissed.'

// The dismissal survives a reload or a trip to another conversation: a finished objective the person already read
// must not come back and cover the chat again. It is keyed by run, so a new `/goal` shows up as usual.
function readDismissed(conversationId: string): string | null {
  try {
    return window.localStorage.getItem(DISMISS_KEY_PREFIX + conversationId)
  } catch {
    return null
  }
}

function writeDismissed(conversationId: string, runId: string) {
  try {
    window.localStorage.setItem(DISMISS_KEY_PREFIX + conversationId, runId)
  } catch {
    // Storage may be full or blocked; the in-memory dismissal still hides the banner for this view.
  }
}

const STATE_TEXT: Record<string, string> = {
  running: 'Objetivo em andamento',
  succeeded: 'Objetivo cumprido',
  interrupted: 'Objetivo parado',
  budget_exceeded: 'Objetivo parado no teto de tokens',
  failed: 'Objetivo parado',
}

/**
 * The `/goal` strip above the composer (0.13 WS-C11). It reads the objective from the API and shows what the agent
 * itself reported with `UpdateGoal` (done with a checklist and its proof, or blocked), when the goal tries again by
 * itself, and offers the three things a person may want: clear it, resume it (with a new token ceiling, if it has one)
 * or, when the agent said "done" too early, continue anyway. It renders nothing when there is no objective.
 */
export function GoalBanner({ client, conversationId, refreshKey }: { client: ApiClient; conversationId: string; refreshKey?: string }) {
  const [goal, setGoal] = useState<GoalStatus | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [dismissedLocal, setDismissedLocal] = useState<{ conversationId: string; runId: string } | null>(null)
  const [capDraft, setCapDraft] = useState<{ key: string; value: string } | null>(null)
  const [openDraft, setOpenDraft] = useState<{ key: string; open: boolean } | null>(null)
  const alive = useRef(true)

  // The cap field starts at the objective's own ceiling and keeps what the person typed for that same stop.
  const capKey = goal ? `${goal.runId}:${goal.state}:${goal.maxTokens}` : ''
  const cap = capDraft && capDraft.key === capKey ? capDraft.value : goal && goal.maxTokens !== null ? String(goal.maxTokens) : ''
  const setCap = (value: string) => setCapDraft({ key: capKey, value })

  const load = useCallback(
    () =>
      getGoal(client, conversationId)
        .then((next) => { if (alive.current) setGoal(next) })
        // The banner is a convenience: a failed read keeps what is on screen.
        .catch(() => undefined),
    [client, conversationId],
  )

  useEffect(() => {
    alive.current = true
    void load()
    return () => { alive.current = false }
  }, [load, refreshKey])

  const running = goal?.state === 'running'
  useEffect(() => {
    if (!running) return undefined
    return setVisibleInterval(() => { void load() }, POLL_MS)
  }, [running, load])

  async function act(work: () => Promise<GoalStatus | null | void>) {
    setBusy(true)
    setError(null)
    try {
      const result = await work()
      if (!alive.current) return
      if (result === undefined) await load()
      else setGoal(result)
      notifyConversationsUpdated()
    } catch (caught: unknown) {
      if (alive.current) setError(goalErrorText(caught))
    } finally {
      if (alive.current) setBusy(false)
    }
  }

  const dismissed = dismissedLocal && dismissedLocal.conversationId === conversationId ? dismissedLocal.runId : readDismissed(conversationId)
  if (!goal || goal.state === 'cancelled' || dismissed === goal.runId) return null

  // A finished objective starts folded (one line plus its actions); any other state starts open. The person's own
  // choice holds until the objective changes state.
  const openKey = `${goal.runId}:${goal.state}`
  const open = openDraft && openDraft.key === openKey ? openDraft.open : goal.state !== 'succeeded'
  const toggleOpen = () => setOpenDraft({ key: openKey, open: !open })
  const dismiss = () => {
    writeDismissed(conversationId, goal.runId)
    setDismissedLocal({ conversationId, runId: goal.runId })
  }

  const update = goal.lastUpdate
  const next = goal.state === 'running' ? nextAttemptText(goal.nextAttempt) : null
  const stopped = goal.state !== 'running' && goal.state !== 'succeeded'
  const parsedCap = Number(cap.replaceAll('.', ''))
  const capValid = /^\d+$/.test(cap.replaceAll('.', '')) && parsedCap >= GOAL_MIN_TOKENS

  function submitResume(event: FormEvent) {
    event.preventDefault()
    if (!goal || busy) return
    const wantsNewCap = goal.state === 'budget_exceeded' && capValid && parsedCap !== goal.maxTokens
    void act(() => resumeGoal(client, conversationId, wantsNewCap ? parsedCap : null))
  }

  return (
    <section className="goal-banner" data-testid="goal-banner" data-state={goal.state} data-open={open ? 'true' : 'false'} aria-label="Objetivo do /goal">
      <header className="goal-banner__head">
        <span className="goal-banner__badge">{STATE_TEXT[goal.state] ?? 'Objetivo'}</span>
        <span className="goal-banner__objective" title={goal.objective}>{goal.objective}</span>
        <button
          type="button"
          className="goal-banner__toggle"
          aria-expanded={open}
          aria-controls={`goal-banner-body-${goal.runId}`}
          onClick={toggleOpen}
        >
          {open ? 'Recolher' : 'Ver detalhes'}
        </button>
      </header>

      {open && (
        <div className="goal-banner__body" id={`goal-banner-body-${goal.runId}`} data-testid="goal-body">
          <dl className="goal-banner__facts">
            <div data-testid="goal-tokens">
              <dt>Tokens</dt>
              <dd>{goalTokensText(goal)}</dd>
            </div>
            <div>
              <dt>Turnos</dt>
              <dd>{goal.turns}</dd>
            </div>
            {goal.idleNudges > 0 && (
              <div data-testid="goal-nudges">
                <dt>Inatividade</dt>
                <dd>{goal.idleNudges === 1 ? '1 cutucada no agente' : `${goal.idleNudges} cutucadas no agente`}</dd>
              </div>
            )}
          </dl>

          {next && <p className="goal-banner__next" data-testid="goal-next-attempt" role="status">{next}.</p>}
          {update && (
            <div className="goal-banner__update" data-testid="goal-update">
              <p className="goal-banner__reason">
                <strong>
                  {update.status === 'blocked' ? 'Bloqueio informado pelo agente' : 'Último UpdateGoal'}
                  {update.accepted === false ? ' (recusado)' : ''}:
                </strong>{' '}
                {update.status === 'blocked' ? (update.blocker ?? update.summary) : update.summary}
              </p>
              {update.status === 'blocked' && update.blocker && update.summary && <p className="goal-banner__reason">{update.summary}</p>}
              {goal.state === 'succeeded' && update.checklist.length > 0 && (
                <ul className="goal-banner__checklist" data-testid="goal-checklist" aria-label="Checklist do objetivo">
                  {update.checklist.map((item, index) => (
                    <li key={`${index}:${item.requirement}`}>
                      <span className="goal-banner__requirement">{item.requirement}</span>
                      {item.evidence && <span className="goal-banner__evidence">{item.evidence}</span>}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
          {stopped && goal.stopReason && <p className="goal-banner__stop">Parou porque: {stopReasonText(goal.stopReason)}.</p>}
        </div>
      )}
      {error && <p className="goal-banner__error" role="alert">{error}</p>}

      <div className="goal-banner__actions">
        {stopped && goal.resumable && (
          <form className="goal-banner__resume" onSubmit={submitResume}>
            {goal.state === 'budget_exceeded' && (
              <label className="goal-banner__cap">
                <span>Novo teto de tokens</span>
                <input type="number" inputMode="numeric" min={GOAL_MIN_TOKENS} step={1000} value={cap} disabled={busy} onChange={(event) => setCap(event.target.value)} />
              </label>
            )}
            <button type="submit" className="button button--primary pipelines-btn" disabled={busy || (goal.state === 'budget_exceeded' && !capValid)}>
              Retomar
            </button>
          </form>
        )}
        {goal.state === 'succeeded' && (
          <>
            <button
              type="button"
              className="button button--secondary pipelines-btn"
              disabled={busy}
              onClick={() => void act(async () => { await startGoal(client, conversationId, goal.objective, goal.maxTokens); return undefined })}
            >
              Continuar mesmo assim
            </button>
            <button type="button" className="button button--secondary pipelines-btn" disabled={busy} onClick={dismiss}>
              Dispensar
            </button>
          </>
        )}
        {goal.state !== 'succeeded' && (
          <button type="button" className="button button--secondary pipelines-btn" disabled={busy} onClick={() => void act(() => clearGoal(client, conversationId, false))}>
            Limpar
          </button>
        )}
        {goal.state === 'running' && (
          <button type="button" className="button button--secondary pipelines-btn" disabled={busy} onClick={() => void act(() => clearGoal(client, conversationId, true))}>
            Limpar e parar o turno
          </button>
        )}
      </div>
    </section>
  )
}
