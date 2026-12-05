import type { ConversationActivityEvent } from './activityTypes'

export type SettledPermissionState = 'allowed' | 'denied'

export function permissionDecisionToState(decision: unknown): SettledPermissionState {
  const raw = typeof decision === 'string' ? decision.trim().toLowerCase() : ''
  if (
    raw === 'allow' ||
    raw === 'allowed' ||
    raw === 'allow_once' ||
    raw === 'allow_conversation' ||
    raw === 'allow_always'
  ) {
    return 'allowed'
  }
  return 'denied'
}

export function extractResolvedPermissionRequestId(event: ConversationActivityEvent): string | null {
  if (
    event.type === 'tool.permission_resolved' ||
    event.type === 'code_mode.permission_resolved'
  ) {
    const fromPayload =
      typeof event.payload?.request_id === 'string' && event.payload.request_id.trim()
        ? event.payload.request_id.trim()
        : typeof event.payload?.permission_request_id === 'string' && event.payload.permission_request_id.trim()
          ? event.payload.permission_request_id.trim()
          : null
    if (fromPayload) return fromPayload
    if (event.toolPermission?.requestId) return event.toolPermission.requestId
  }
  return null
}

/**
 * Derive durably settled permission request IDs from conversation activity events.
 * Covers:
 * 1. Explicit `tool.permission_resolved` / `code_mode.permission_resolved` events (web, Discord, timeout, cancel).
 * 2. Subsequent `tool.finished` / `tool.completed` / `tool.failed` carrying `payload.permission_request_id`.
 * 3. Subsequent `tool.finished` / `tool.completed` / `tool.failed` with the same `invocationId` (same turn)
 *    as a permission request — once that tool call finishes, its permission prompt is no longer pending.
 * 4. Any event whose own `toolPermission.state` is already `'allowed'` or `'denied'`.
 */
export function collectDurableSettledPermissions(
  events: readonly ConversationActivityEvent[],
): Map<string, SettledPermissionState> {
  const settled = new Map<string, SettledPermissionState>()
  const requestsByInvocation = new Map<string, string[]>()

  const invocationKey = (turnId: string | undefined, invocationId: string | undefined): string | null => {
    const inv = typeof invocationId === 'string' ? invocationId.trim() : ''
    if (!inv) return null
    return `${turnId ?? ''}::${inv}`
  }

  for (const event of events) {
    const perm = event.toolPermission
    if (perm?.requestId) {
      if (perm.state === 'allowed' || perm.state === 'denied') {
        settled.set(perm.requestId, perm.state)
      } else {
        const invId =
          event.invocationId ??
          (typeof event.payload?.invocation_id === 'string' ? event.payload.invocation_id : undefined)
        const key = invocationKey(perm.turnId ?? event.turnId, invId)
        if (key) {
          const list = requestsByInvocation.get(key)
          if (list) {
            if (!list.includes(perm.requestId)) list.push(perm.requestId)
          } else {
            requestsByInvocation.set(key, [perm.requestId])
          }
        }
      }
    }

    const resolvedReqId = extractResolvedPermissionRequestId(event)
    if (resolvedReqId) {
      const status = typeof event.payload?.status === 'string' ? event.payload.status.trim().toLowerCase() : ''
      const channel = typeof event.payload?.channel === 'string' ? event.payload.channel.trim().toLowerCase() : ''
      const state: SettledPermissionState =
        status === 'timed_out' || status === 'cancelled' || channel === 'timeout' || channel === 'cancelled'
          ? 'denied'
          : permissionDecisionToState(event.payload?.decision)
      settled.set(resolvedReqId, state)
      continue
    }

    if (
      event.type === 'tool.finished' ||
      event.type === 'tool.completed' ||
      event.type === 'tool.failed'
    ) {
      const toolFailed =
        event.type === 'tool.failed' ||
        event.state === 'failed' ||
        event.state === 'cancelled' ||
        event.status === 'failed' ||
        event.status === 'cancelled' ||
        Boolean(event.errorCode)
      const inferredState: SettledPermissionState = toolFailed ? 'denied' : 'allowed'

      const payloadReqId =
        typeof event.payload?.permission_request_id === 'string' && event.payload.permission_request_id.trim()
          ? event.payload.permission_request_id.trim()
          : null
      if (payloadReqId && !settled.has(payloadReqId)) {
        settled.set(payloadReqId, inferredState)
      }

      const invId =
        event.invocationId ??
        (typeof event.payload?.invocation_id === 'string' ? event.payload.invocation_id : undefined)
      const key = invocationKey(event.turnId, invId)
      if (key) {
        const pendingIds = requestsByInvocation.get(key)
        if (pendingIds) {
          for (const reqId of pendingIds) {
            if (!settled.has(reqId)) {
              settled.set(reqId, inferredState)
            }
          }
        }
      }
    }
  }

  return settled
}
