import type { ConversationMessage } from '../../api/conversations'

export type SubagentNotificationStatus =
  | 'completed'
  | 'failed'
  | 'stopped'
  | 'stalled'
  | 'stalled_critical'
  | 'dead_worker'

export type SubagentNotificationItem = {
  agentId: string
  name: string
  status: SubagentNotificationStatus
  kind: 'finished' | 'health_alert'
  summary: string
  idleSeconds: number | null
  currentTool: string | null
}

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

const SUBAGENT_XML_TAG_RE =
  /<(subagent-finished|subagent-health-alert)\b([^>]*?)(?:\/>|>([\s\S]*?)<\/\1>)/gi

const XML_ATTR_RE = /([a-zA-Z_][\w-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/g

function decodeXmlEntities(value: string): string {
  return value
    .replace(/&quot;/g, '"')
    .replace(/&apos;|&#39;/g, "'")
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&amp;/g, '&')
}

function parseXmlAttrs(rawAttrs: string): Record<string, string> {
  const attrs: Record<string, string> = {}
  XML_ATTR_RE.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = XML_ATTR_RE.exec(rawAttrs)) !== null) {
    const key = match[1].toLowerCase()
    const rawValue = match[2] ?? match[3] ?? ''
    attrs[key] = decodeXmlEntities(rawValue)
  }
  return attrs
}

function normalizeFinishedStatus(raw: string | undefined): 'completed' | 'failed' | 'stopped' {
  const normalized = String(raw ?? '').trim().toLowerCase()
  if (normalized === 'failed' || normalized === 'error') return 'failed'
  if (normalized === 'stopped' || normalized === 'cancelled' || normalized === 'canceled') {
    return 'stopped'
  }
  return 'completed'
}

function normalizeHealthAlertStatus(
  raw: string | undefined,
): 'stalled' | 'stalled_critical' | 'dead_worker' | 'failed' {
  const normalized = String(raw ?? '').trim().toLowerCase()
  if (normalized === 'stalled_critical') return 'stalled_critical'
  if (normalized === 'dead_worker' || normalized === 'dead') return 'dead_worker'
  if (normalized === 'failed' || normalized === 'error') return 'failed'
  return 'stalled'
}

function cleanFinishedSummary(rawBody: string): string {
  const unescaped = decodeXmlEntities(rawBody.replace(/<\\\/subagent-finished>/gi, '</subagent-finished>'))
  const lines = unescaped
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter((line) => line.length > 0 && !/^relat[óo]rio\s*:/i.test(line))
  return lines.join(' ').trim()
}

function isInsideFencedCodeBlock(source: string, index: number): boolean {
  const prefix = source.slice(0, index)
  const fenceCount = (prefix.match(/```/g) ?? []).length
  return fenceCount % 2 === 1
}

/**
 * Parses backend-injected `<subagent-finished>` and `<subagent-health-alert>`
 * wakeup payloads (whether raw or framed by `frame_untrusted_content` /
 * `<subagent-report ...>`) so the chat can render them as discreet clickable
 * status rows instead of raw XML user bubbles.
 */
export function parseSubagentSystemNotification(
  message: Pick<ConversationMessage, 'role' | 'content' | 'internal'>,
): SubagentNotificationItem[] | null {
  if (message.role !== 'user') return null
  const content = (message.content ?? '').trim()
  if (!content) return null
  if (
    !/<subagent-finished\b/i.test(content) &&
    !/<subagent-health-alert\b/i.test(content)
  ) {
    return null
  }

  const items: SubagentNotificationItem[] = []
  SUBAGENT_XML_TAG_RE.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = SUBAGENT_XML_TAG_RE.exec(content)) !== null) {
    if (isInsideFencedCodeBlock(content, match.index)) continue
    const tag = match[1].toLowerCase()
    const attrs = parseXmlAttrs(match[2] ?? '')
    const rawBody = match[3] ?? ''
    const agentId = (attrs.agent_id ?? attrs.agentid ?? '').trim()
    const rawName = (attrs.name ?? '').trim()
    if (!agentId && !rawName) continue
    const name = rawName || agentId

    if (tag === 'subagent-finished') {
      const status = normalizeFinishedStatus(attrs.status)
      items.push({
        agentId: agentId || name,
        name,
        status,
        kind: 'finished',
        summary: cleanFinishedSummary(rawBody),
        idleSeconds: null,
        currentTool: null,
      })
      continue
    }

    const alertStatus = normalizeHealthAlertStatus(attrs.kind ?? attrs.status)
    const rawIdle = attrs.idle_seconds ?? attrs.idleseconds
    const parsedIdle = rawIdle !== undefined && rawIdle.trim() !== '' ? Number(rawIdle) : Number.NaN
    const idleSeconds = Number.isFinite(parsedIdle) && parsedIdle >= 0 ? Math.round(parsedIdle) : null
    const currentTool = (attrs.current_tool ?? attrs.currenttool ?? '').trim() || null
    const summary = decodeXmlEntities(
      rawBody.replace(/<\\\/subagent-health-alert>/gi, '</subagent-health-alert>'),
    ).trim()

    items.push({
      agentId: agentId || name,
      name,
      status: alertStatus,
      kind: 'health_alert',
      summary,
      idleSeconds,
      currentTool,
    })
  }

  return items.length > 0 ? items : null
}

/**
 * Identifies internal wakeup / system-injected prompts stored with `role === 'user'`
 * so they are never rendered as human-sent chat bubbles on Web/Desktop.
 *
 * Subagent return / health-alert notices are excluded here because `ChatMessageRow`
 * renders them as discreet single-line status notices instead of user bubbles.
 */
export function isInternalSystemMessage(
  message: Pick<ConversationMessage, 'role' | 'content' | 'internal'>,
): boolean {
  if (message.role !== 'user') return false
  if (parseSubagentSystemNotification(message) !== null) return false
  if (message.internal === true) return true
  const trimmed = (message.content ?? '').trimStart()
  if (!trimmed) return false
  const lowered = trimmed.toLowerCase()
  if (INTERNAL_USER_MESSAGE_PREFIXES.some((prefix) => lowered.startsWith(prefix))) {
    return true
  }
  return INTERNAL_BRACKET_RE.test(trimmed)
}
