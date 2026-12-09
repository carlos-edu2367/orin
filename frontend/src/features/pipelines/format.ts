/** Small formatters shared by the pipeline screens. pt-BR, no emojis; a missing cost is never a zero. */
import type { PipelineSource } from '../../api/pipelines'

export function formatTokens(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return value.toLocaleString('pt-BR')
}

/** `null` means the price was not known (a subscription without a price, for example). */
export function formatCost(value: number | null | undefined, known = true): string {
  if (value === null || value === undefined) return 'sem preço'
  const text = `US$ ${value.toLocaleString('pt-BR', { minimumFractionDigits: 2, maximumFractionDigits: value < 1 ? 4 : 2 })}`
  return known ? text : `${text} (parcial)`
}

export function formatDuration(milliseconds: number | null | undefined): string {
  if (milliseconds === null || milliseconds === undefined) return '—'
  const seconds = Math.round(milliseconds / 1000)
  if (seconds < 60) return `${seconds} s`
  const minutes = Math.floor(seconds / 60)
  if (minutes < 60) return `${minutes} min ${String(seconds % 60).padStart(2, '0')} s`
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, '0')} min`
}

export function formatSeconds(seconds: number | null | undefined): string {
  return seconds === null || seconds === undefined ? '—' : formatDuration(seconds * 1000)
}

export const SOURCE_LABEL: Record<PipelineSource, string> = {
  builtin: 'Prontos',
  user: 'Seus pipelines',
  project: 'Do projeto',
}

export const RUN_STATE_LABEL: Record<string, string> = {
  running: 'Em execução',
  succeeded: 'Concluída',
  failed: 'Falhou',
  cancelled: 'Cancelada',
  interrupted: 'Interrompida',
  budget_exceeded: 'Orçamento esgotado',
}

/** `HH:MM` in the person's time zone, or `null` when the text is not a date. */
export function formatClock(iso: string | null | undefined): string | null {
  if (!iso) return null
  const time = Date.parse(iso)
  if (!Number.isFinite(time)) return null
  return new Date(time).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' })
}

/** The line that says when the goal tries again by itself, or `null` when nothing is scheduled. */
export function nextAttemptText(next: { kind: string; errorCode: string; attempt: number; nextAttemptAt: string } | null): string | null {
  if (!next) return null
  const at = formatClock(next.nextAttemptAt)
  if (!at) return null
  if (next.kind === 'quota') return `Limite de uso; nova tentativa às ${at}`
  const code = next.errorCode ? ` ${next.errorCode}` : ''
  return `Nova tentativa às ${at} (falha temporária${code}, tentativa ${next.attempt})`
}

export const STOP_REASON_LABEL: Record<string, string> = {
  paused: 'pausada pela pessoa',
  budget: 'o orçamento acabou',
  plan_mode: 'a conversa está no Modo Plano',
  cancelled: 'cancelada pela pessoa',
  input_invalid: 'uma entrada ficou inválida',
  engine_error: 'erro interno do motor',
  no_progress: 'sem progresso entre as voltas',
  loop_limit: 'o limite de voltas acabou',
  resume_conflict: 'conflito ao retomar',
  done: 'o agente provou que concluiu',
  blocked: 'o agente informou um bloqueio',
  unrecoverable: 'erro sem solução automática (autenticação ou modelo inexistente)',
  retry_exhausted: 'as 8 tentativas seguidas falharam',
  turn_failed: 'o turno falhou',
  turn_cancelled: 'o turno foi cancelado',
  waiting_user: 'esperando a sua resposta',
  reconciliation: 'conferindo o efeito de uma ação externa',
  // Rows written before the agent proved completion by itself (no evaluator any more).
  evaluator_failed: 'a verificação automática antiga falhou',
  max_turns: 'o limite de turnos acabou',
  send_failed: 'não foi possível enviar o turno',
  cleared: 'limpo pela pessoa',
  superseded: 'substituído por um novo objetivo',
  conversation_deleted: 'a conversa foi apagada',
}

/**
 * The words of the `goal.continued`, `goal.idle_nudged` and `goal.retry_scheduled` chips in the timeline. Built from the
 * payload so the time reads in the person's own zone; the server's `summary` is the fallback.
 */
export function goalChipText(type: string, payload: Record<string, unknown> | undefined, summary: string): string {
  const data = payload ?? {}
  if (type === 'goal.continued') {
    const index = typeof data.turn_index === 'number' && Number.isFinite(data.turn_index) ? data.turn_index : null
    return index !== null ? `Objetivo: continuação ${index}` : summary || 'Objetivo: continuação'
  }
  if (type === 'goal.idle_nudged') {
    const minutes = typeof data.minutes === 'number' && Number.isFinite(data.minutes) ? Math.round(data.minutes) : null
    return minutes !== null ? `Sem ação há ${minutes} min; o agente foi cutucado` : summary || 'Sem ação por um tempo; o agente foi cutucado'
  }
  if (type === 'goal.retry_scheduled') {
    const at = formatClock(typeof data.next_attempt_at === 'string' ? data.next_attempt_at : null)
    if (!at) return summary || 'Nova tentativa agendada'
    if (data.kind === 'quota') return `Limite de uso; nova tentativa às ${at}`
    const code = typeof data.error_code === 'string' && data.error_code ? ` (${data.error_code})` : ''
    return `Nova tentativa às ${at}${code ? ` · falha temporária${code}` : ''}`
  }
  return summary
}

export function stopReasonText(reason: string | null): string | null {
  if (!reason) return null
  return STOP_REASON_LABEL[reason] ?? reason.replaceAll('_', ' ')
}

/** The visual weight of a state: a badge class suffix. State is always also written in words. */
export function toneOf(state: string): 'ok' | 'warn' | 'bad' | 'live' | 'muted' {
  if (state === 'succeeded' || state === 'reused') return 'ok'
  if (state === 'failed' || state === 'gate_failed' || state === 'cancelled') return 'bad'
  if (state === 'budget_exceeded' || state === 'interrupted' || state === 'stalled' || state === 'retrying') return 'warn'
  if (state === 'running') return 'live'
  return 'muted'
}
