import type { ConversationMessage } from '../api/types';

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
  '[contexto anterior da conversa]',
  '<system-reminder>',
  'esta é uma execução agendada acontecendo agora.',
] as const;

const INTERNAL_BRACKET_RE = /^\[\s*(?:sistema|system)\s*[·:\-—|]/i;

/**
 * Returns true when a `role === 'user'` row is actually an internal system/wakeup
 * prompt injected for the agent rather than a message sent by the human user.
 */
export function isInternalSystemMessage(
  message: Pick<ConversationMessage, 'role' | 'content' | 'internal' | 'metadata'>,
): boolean {
  if (message.role !== 'user') return false;
  if (message.internal === true) return true;
  if (message.metadata && message.metadata.internal === true) return true;
  const trimmed = (message.content ?? '').trimStart();
  if (!trimmed) return false;
  const lowered = trimmed.toLowerCase();
  if (INTERNAL_USER_MESSAGE_PREFIXES.some((prefix) => lowered.startsWith(prefix))) {
    return true;
  }
  return INTERNAL_BRACKET_RE.test(trimmed);
}
