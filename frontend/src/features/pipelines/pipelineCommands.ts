/**
 * `/goal`, `/pipeline` and `/pipelines` (0.13 WS-C11). Parsing is pure and tested apart from the handlers.
 * None of these sends anything to the model: `/goal` starts the objective through the API, and the other two navigate.
 */
import type { ApiClient } from '../../api/client'
import { ApiError } from '../../api/errors'
import { clearGoal, getGoal, resumeGoal, startGoal, type GoalStatus } from '../../api/pipelines'
import { notifyConversationsUpdated } from '../sessions/sessionStore'
import { formatTokens, nextAttemptText, stopReasonText } from './format'

/** The smallest ceiling the server accepts. There is no largest one: by default a goal has no ceiling at all. */
export const GOAL_MIN_TOKENS = 1_000

export const GOAL_USAGE = 'Uso: /goal <objetivo> [--max-tokens N | --budget N] · /goal status · /goal clear · /goal resume [--max-tokens N]'
const TOKEN_EXAMPLES = 'Use um número, como 500k, 2M, 1,5M ou 2.000.000.'
export const PIPELINE_USAGE = 'Uso: /pipeline <id> [chave=valor ...]. Valores com espaço vão entre aspas. Veja os ids em /pipelines.'

export type GoalCommand =
  | { kind: 'start'; objective: string; maxTokens: number | null }
  | { kind: 'status' }
  | { kind: 'clear' }
  | { kind: 'resume'; maxTokens: number | null }
  | { kind: 'error'; message: string }

/**
 * A token amount as a person types it: `500k`, `2M`, `1,5M`, `2.5m`, `2.000.000`, `2_000_000`, `50000`.
 * With a `k`/`m` suffix the one separator is a decimal point; without one, `.`, `,` and `_` only group digits.
 * Returns `null` when the text is not an amount.
 */
export function parseTokenAmount(text: string): number | null {
  const raw = text.trim().toLowerCase()
  const suffixed = /^(\d+)(?:[.,](\d+))?([km])$/.exec(raw)
  if (suffixed) {
    const factor = suffixed[3] === 'm' ? 1_000_000 : 1_000
    const value = Math.round(Number(`${suffixed[1]}.${suffixed[2] ?? '0'}`) * factor)
    return Number.isSafeInteger(value) ? value : null
  }
  if (!/^\d[\d._,]*$/.test(raw)) return null
  const value = Number(raw.replace(/[._,]/g, ''))
  return Number.isSafeInteger(value) ? value : null
}

const TOKENS_FLAG = /(?:^|\s)--(max-tokens|budget)(?:=|\s+)(\S+)/
const TOKENS_FLAG_WITHOUT_VALUE = /(?:^|\s)--(max-tokens|budget)\s*$/

function readMaxTokens(args: string): { rest: string; maxTokens: number | null; error: string | null } {
  const match = TOKENS_FLAG.exec(args)
  if (!match) {
    const bare = TOKENS_FLAG_WITHOUT_VALUE.exec(args)
    return bare
      ? { rest: args, maxTokens: null, error: `--${bare[1]} precisa de um número. ${TOKEN_EXAMPLES} ${GOAL_USAGE}` }
      : { rest: args.trim(), maxTokens: null, error: null }
  }
  const rest = (args.slice(0, match.index) + ' ' + args.slice(match.index + match[0].length)).replace(/\s+/g, ' ').trim()
  const value = parseTokenAmount(match[2])
  if (value === null) return { rest, maxTokens: null, error: `--${match[1]}: não entendi "${match[2]}". ${TOKEN_EXAMPLES}` }
  if (value < GOAL_MIN_TOKENS) return { rest, maxTokens: null, error: `--${match[1]} deve ser pelo menos ${formatTokens(GOAL_MIN_TOKENS)}.` }
  return { rest, maxTokens: value, error: null }
}

export function parseGoalArgs(args: string): GoalCommand {
  const clean = args.trim()
  if (!clean) return { kind: 'error', message: GOAL_USAGE }
  const { rest, maxTokens, error } = readMaxTokens(clean)
  if (error) return { kind: 'error', message: error }
  const word = rest.toLowerCase()
  if (word === 'status') return { kind: 'status' }
  if (word === 'clear') return { kind: 'clear' }
  if (word === 'resume') return { kind: 'resume', maxTokens }
  if (!rest) return { kind: 'error', message: GOAL_USAGE }
  return { kind: 'start', objective: rest, maxTokens }
}

const FENCE_RE = /^[ \t]*(`{3,}|~{3,})/
const GOAL_LINE_RE = /^[ \t]*\/goal(?:\s|$)/i
const GOAL_LINE_WITH_ARGS_RE = /^[ \t]*\/goal[ \t]+(.+)$/i

/**
 * Recognizes a `/goal <objective>` directive written on the final non-empty line of a multi-line prompt
 * (e.g. context/paths followed by `\n/goal <objective>`). Returns `null` when the message already starts
 * with `/` (handled by `parseSlash`), when `/goal` is inside a fenced code block, when multiple `/goal`
 * lines appear (documentation/examples), or when the trailing line is a sub-command (`status`/`clear`/`resume`).
 */
export function extractTrailingGoal(text: string): { args: string; promptPrefix: string } | null {
  const trimmed = text.trim()
  if (!trimmed || trimmed.startsWith('/')) return null
  const lines = text.split(/\r?\n/)
  let lastNonEmptyIdx = -1
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    if (lines[i].trim().length > 0) {
      lastNonEmptyIdx = i
      break
    }
  }
  if (lastNonEmptyIdx <= 0) return null

  let fenceChar: '`' | '~' | null = null
  let fenceLen = 0
  let goalLinesOutsideFence = 0
  let lastLineInFence = false
  for (let i = 0; i <= lastNonEmptyIdx; i += 1) {
    const line = lines[i]
    const fence = FENCE_RE.exec(line)
    if (fence) {
      const marker = fence[1]
      const ch = marker[0] as '`' | '~'
      if (fenceChar === null) {
        fenceChar = ch
        fenceLen = marker.length
      } else if (fenceChar === ch && marker.length >= fenceLen && line.slice(fence[0].length).trim() === '') {
        fenceChar = null
        fenceLen = 0
      }
      if (i === lastNonEmptyIdx) lastLineInFence = true
      continue
    }
    if (fenceChar !== null) {
      if (i === lastNonEmptyIdx) lastLineInFence = true
      continue
    }
    if (GOAL_LINE_RE.test(line)) goalLinesOutsideFence += 1
  }
  if (lastLineInFence || goalLinesOutsideFence !== 1) return null

  const match = GOAL_LINE_WITH_ARGS_RE.exec(lines[lastNonEmptyIdx])
  if (!match) return null
  const args = match[1].trim()
  const parsed = parseGoalArgs(args)
  if (parsed.kind !== 'start' && parsed.kind !== 'error') return null
  const promptPrefix = lines.slice(0, lastNonEmptyIdx).join('\n').trim()
  if (!promptPrefix) return null
  return { args, promptPrefix }
}

/** Combine the prompt written before a trailing `/goal` line with the cleaned objective text. */
export function composeGoalFirstMessage(promptPrefix: string, objective: string): string {
  const prefix = promptPrefix.trim()
  const obj = objective.trim()
  if (!prefix) return obj
  return obj ? `${prefix}\n\n${obj}` : prefix
}

export type PipelineCommand =
  | { kind: 'open'; pipelineId: string; inputs: Record<string, string> }
  | { kind: 'error'; message: string }

/** Splits on spaces but keeps "quoted text" together. */
function words(text: string): string[] {
  const out: string[] = []
  const pattern = /(?:[^\s"']+|"[^"]*"|'[^']*')+/g
  for (const match of text.matchAll(pattern)) out.push(match[0])
  return out
}

function unquote(value: string): string {
  return value.replace(/^(["'])(.*)\1$/s, '$2')
}

export function parsePipelineArgs(args: string): PipelineCommand {
  const parts = words(args.trim())
  if (parts.length === 0) return { kind: 'error', message: PIPELINE_USAGE }
  const pipelineId = parts[0].toLowerCase()
  if (!/^[a-z0-9][a-z0-9-]{0,63}$/.test(pipelineId)) {
    return { kind: 'error', message: `"${parts[0]}" não é um id de pipeline válido (letras minúsculas, números e "-"). ${PIPELINE_USAGE}` }
  }
  const inputs: Record<string, string> = {}
  for (const part of parts.slice(1)) {
    const split = part.indexOf('=')
    if (split <= 0) return { kind: 'error', message: `"${part}" não tem a forma chave=valor. ${PIPELINE_USAGE}` }
    const key = part.slice(0, split)
    if (!/^[A-Za-z_][A-Za-z0-9_-]{0,63}$/.test(key)) return { kind: 'error', message: `"${key}" não é um nome de entrada válido.` }
    inputs[key] = unquote(part.slice(split + 1))
  }
  return { kind: 'open', pipelineId, inputs }
}

/** The address that opens the panel with a run form already filled in. */
export function pipelineFormPath(conversationId: string | null, pipelineId: string, inputs: Record<string, string> = {}): string {
  const query = new URLSearchParams()
  if (conversationId) query.set('conversation', conversationId)
  query.set('pipeline', pipelineId)
  query.set('run', '1')
  for (const [key, value] of Object.entries(inputs)) query.set(`in.${key}`, value)
  return `/pipelines?${query.toString()}`
}

const GOAL_ERRORS: Record<string, string> = {
  GOAL_ACTIVE: 'Já existe um objetivo ativo nesta conversa. Use /goal clear para encerrá-lo antes de começar outro.',
  GOAL_NOT_FOUND: 'Não há objetivo ativo ou parado nesta conversa.',
  GOAL_NOT_RESUMABLE: 'Este objetivo não pode ser retomado (já terminou ou foi limpo). Comece outro com /goal <objetivo>.',
  GOAL_OBJECTIVE_INVALID: 'Escreva o objetivo (até 100.000 caracteres).',
  GOAL_MAX_TOKENS_INVALID: `--max-tokens deve ser pelo menos ${formatTokens(GOAL_MIN_TOKENS)}.`,
}

export function goalErrorText(error: unknown): string {
  if (error instanceof ApiError) {
    if (GOAL_ERRORS[error.code]) return GOAL_ERRORS[error.code]
    if (error.status === 429) return 'Muitos pedidos seguidos. Espere um instante e tente de novo.'
    if (error.status === 404) return 'O /goal não está disponível neste Orin.'
    if (error.serverMessage) return error.serverMessage
  }
  return 'Não foi possível executar o /goal. Tente de novo.'
}

/** What the person is told when a goal starts: with or without a token ceiling. */
export function goalStartedText(maxTokens: number | null): string {
  return maxTokens === null
    ? 'Objetivo iniciado. Sem teto de tokens; o Orin continua em turnos até o agente provar que terminou (UpdateGoal com checklist).'
    : `Objetivo iniciado. Teto de ${formatTokens(maxTokens)} tokens; o Orin continua em turnos até o agente provar que terminou (UpdateGoal com checklist) ou o teto acabar.`
}

const GOAL_STATE_TEXT: Record<string, string> = {
  running: 'em andamento',
  succeeded: 'cumprido',
  interrupted: 'interrompido',
  budget_exceeded: 'teto de tokens atingido',
  cancelled: 'limpo',
}

/** `12.000 de 300.000 · restam 288.000` with a ceiling, `12.000 usados (sem teto)` without one. */
export function goalTokensText(goal: Pick<GoalStatus, 'windowUsedTokens' | 'maxTokens' | 'remainingTokens'>): string {
  if (goal.maxTokens === null) return `${formatTokens(goal.windowUsedTokens)} usados (sem teto)`
  const left = goal.remainingTokens === null ? '' : ` · restam ${formatTokens(goal.remainingTokens)}`
  return `${formatTokens(goal.windowUsedTokens)} de ${formatTokens(goal.maxTokens)}${left}`
}

export function goalSummaryLines(goal: GoalStatus): string[] {
  const lines = [
    `Objetivo: ${goal.objective}`,
    `Estado: ${GOAL_STATE_TEXT[goal.state] ?? 'parado'}${goal.stopReason ? ` (${stopReasonText(goal.stopReason)})` : ''}`,
    `Tokens: ${goalTokensText(goal)} · turnos: ${goal.turns}`,
  ]
  const next = nextAttemptText(goal.nextAttempt)
  if (next) lines.push(next)
  if (goal.idleNudges > 0) lines.push(`Cutucadas por inatividade: ${goal.idleNudges}`)
  const update = goal.lastUpdate
  if (update) {
    const label = update.status === 'complete' ? 'concluído' : 'bloqueado'
    lines.push(`Último UpdateGoal (${label}${update.accepted === false ? ', recusado' : ''})${update.summary ? `: ${update.summary}` : ''}`)
    if (update.status === 'blocked' && update.blocker) lines.push(`Bloqueio: ${update.blocker}`)
    for (const item of update.checklist) lines.push(`- ${item.requirement}${item.evidence ? `: ${item.evidence}` : ''}`)
  }
  return lines
}

export type PipelineCommandDeps = {
  client: ApiClient
  conversationId?: string
  navigate: (path: string) => void
  notify: (text: string) => void
  openInfo: (panel: { kind: 'text'; title: string; lines: string[] }) => void
  /**
   * The home screen's way to start `/goal <objetivo>` with no conversation open: it creates the conversation and the
   * goal in one action (same model, mode and folder as a normal message) and opens it. Without it, `/goal` asks for a conversation.
   */
  startGoalConversation?: (goal: { objective: string; maxTokens: number | null }) => Promise<void>
  /**
   * Optional prompt text written before a trailing `/goal <objetivo>` line in an existing chat;
   * preserved as the first message sent to the model while `objective` stays the goal's declared objective.
   */
  goalPromptPrefix?: string
}

type Handler = (args: string) => Promise<void> | void

export function pipelineCommandHandlers(deps: PipelineCommandDeps): Record<string, Handler> {
  const conversationId = deps.conversationId ?? ''
  return {
    goal: async (args) => {
      const command = parseGoalArgs(args)
      if (command.kind === 'error') { deps.notify(command.message); return }
      if (!conversationId) {
        if (command.kind === 'start' && deps.startGoalConversation) {
          try {
            await deps.startGoalConversation({ objective: command.objective, maxTokens: command.maxTokens })
          } catch (error) {
            deps.notify(goalErrorText(error))
          }
          return
        }
        deps.notify(command.kind === 'start' ? 'Abra uma conversa para usar o /goal.' : `Abra uma conversa para usar o /goal ${command.kind}.`)
        return
      }
      try {
        if (command.kind === 'start') {
          const firstMessage = deps.goalPromptPrefix
            ? composeGoalFirstMessage(deps.goalPromptPrefix, command.objective)
            : undefined
          const started = await startGoal(deps.client, conversationId, command.objective, command.maxTokens, firstMessage)
          notifyConversationsUpdated()
          deps.notify(goalStartedText(started.maxTokens))
        } else if (command.kind === 'status') {
          const goal = await getGoal(deps.client, conversationId)
          if (!goal) { deps.notify('Não há objetivo nesta conversa. Comece um com /goal <objetivo>.'); return }
          deps.openInfo({ kind: 'text', title: 'Objetivo (/goal)', lines: goalSummaryLines(goal) })
        } else if (command.kind === 'clear') {
          await clearGoal(deps.client, conversationId, false)
          notifyConversationsUpdated()
          deps.notify('Objetivo encerrado. O turno em andamento, se houver, termina normalmente.')
        } else {
          await resumeGoal(deps.client, conversationId, command.maxTokens)
          notifyConversationsUpdated()
          deps.notify('Objetivo retomado.')
        }
      } catch (error) {
        deps.notify(goalErrorText(error))
      }
    },
    pipeline: (args) => {
      const command = parsePipelineArgs(args)
      if (command.kind === 'error') { deps.notify(command.message); return }
      deps.navigate(pipelineFormPath(conversationId || null, command.pipelineId, command.inputs))
    },
    pipelines: () => {
      deps.navigate(conversationId ? `/pipelines?conversation=${encodeURIComponent(conversationId)}` : '/pipelines')
    },
  }
}
