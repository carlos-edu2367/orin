import type { ConversationMessage } from '../../api/conversations'

const INTERNAL_USER_MESSAGE_PREFIXES = [
  '[sistema ·',
  '[sistema:',
  '[sistema]',
  '[system ·',
  '[system:',
  '[system]',
  '[wakeup',
  '[internal',
  '[background process ',
  '[pulse initiative dispatch',
  '[contexto anterior da conversa]',
  '<system-reminder>',
  'esta é uma execução agendada acontecendo agora.',
] as const

const INTERNAL_BRACKET_RE = /^\[\s*(?:sistema|system)\s*[·:\-—|]/i

/**
 * Identifies internal wakeup / system-injected prompts stored with `role === 'user'`
 * so they are never rendered as human-sent chat bubbles on Web/Desktop.
 */
export function isInternalSystemMessage(
  message: Pick<ConversationMessage, 'role' | 'content' | 'internal'>,
): boolean {
  if (message.role !== 'user') return false
  if (message.internal === true) return true
  const trimmed = (message.content ?? '').trimStart()
  if (!trimmed) return false
  const lowered = trimmed.toLowerCase()
  if (INTERNAL_USER_MESSAGE_PREFIXES.some((prefix) => lowered.startsWith(prefix))) {
    return true
  }
  return INTERNAL_BRACKET_RE.test(trimmed)
}
