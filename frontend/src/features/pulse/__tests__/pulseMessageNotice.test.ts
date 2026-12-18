import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  GLOBAL_EVENT_TYPES,
  PULSE_GLOBAL_EVENT_TYPES,
  isPulseGlobalEventKind,
} from '../../realtime/globalEventsClient'
import {
  PULSE_SEEN_STORAGE_KEY,
  PULSE_TOAST_COALESCE_WINDOW_MS,
  createPulseNoticeDeduplicator,
  decidePulseNoticeChannel,
  dispatchPulseMessageNotice,
  parsePulseMessageNotice,
  upsertPulseToastStack,
} from '../pulseMessageNotice'

describe('pulseMessageNotice', () => {
  beforeEach(() => {
    window.sessionStorage.clear()
  })

  it('registers pulse.message.delivered in GLOBAL_EVENT_TYPES and PULSE_GLOBAL_EVENT_TYPES', () => {
    expect(PULSE_GLOBAL_EVENT_TYPES).toContain('pulse.message.delivered')
    expect(GLOBAL_EVENT_TYPES).toContain('pulse.message.delivered')
    expect(isPulseGlobalEventKind('pulse.message.delivered')).toBe(true)
  })

  it('parses contract 3.2 pulse.message.delivered, fallback pulse.initiative.created, SSE envelope created_at, and i18n default name', () => {
    const nowIso = new Date().toISOString()
    const delivered = parsePulseMessageNotice('pulse.message.delivered', {
      pulse_id: 'pulse_main',
      pulse_name: 'Ameixa',
      conversation_id: 'conv_pulse_1',
      message_id: 'msg_101',
      preview: 'Achei **novos dados** sobre [Reclamação de acesso](https://example.com/r).',
      kind: 'proactive',
      anchor_label: 'meta Reclamação de acesso',
      occurred_at: nowIso,
    })

    expect(delivered).toEqual({
      dedupKey: 'msg_101',
      messageId: 'msg_101',
      pulseId: 'pulse_main',
      pulseName: 'Ameixa',
      conversationId: 'conv_pulse_1',
      preview: 'Achei novos dados sobre Reclamação de acesso.',
      nativeTitle: 'Ameixa',
      kind: 'proactive',
      anchorLabel: 'meta Reclamação de acesso',
      occurredAt: nowIso,
    })

    // Envelope-level `created_at` (MINOR 7), envelope `pulse_id`, + i18n fallback name (MINOR 9)
    const fallback = parsePulseMessageNotice(
      'pulse.initiative.created',
      {
        created_at: nowIso,
        pulse_id: 'pulse_envelope_id',
        payload: {
          initiative_id: 'init_7',
          conversation_id: 'conv_pulse_1',
          message_id: 'msg_102',
          title: 'Resumo pronto',
          proactive_message: 'Confira os itens.',
          urgency: 'normal',
        },
      },
      { locale: 'pt-BR' },
    )
    expect(fallback?.messageId).toBe('msg_102')
    expect(fallback?.pulseId).toBe('pulse_envelope_id')
    expect(fallback?.conversationId).toBe('conv_pulse_1')
    expect(fallback?.occurredAt).toBe(nowIso)
    expect(fallback?.pulseName).toBe('Pulse')

    // Stale SSE envelope `created_at` is rejected by freshness check
    const staleEnvelope = parsePulseMessageNotice('pulse.initiative.created', {
      created_at: new Date(Date.now() - 300_000).toISOString(),
      payload: {
        initiative_id: 'init_old',
        pulse_id: 'pulse_main',
        title: 'Antiga',
      },
    })!
    expect(staleEnvelope.occurredAt).not.toBeNull()
    expect(dispatchPulseMessageNotice(staleEnvelope)).toBe('stale')

    const quietDigest = parsePulseMessageNotice('pulse.initiative.created', {
      initiative_id: 'init_quiet',
      kind: 'feed_item',
      urgency: 'digest',
      title: 'Silencioso',
    })
    expect(quietDigest).toBeNull()
  })

  it('enforces single-point native / toast / none channel decision and respects system_notifications', () => {
    const notice = { conversationId: 'conv_1' }

    // 1. Window hidden/minimized -> native (with system_notifications enabled)
    expect(
      decidePulseNoticeChannel(notice, {
        isWindowAway: true,
        activeConversationId: 'conv_1',
        systemNotificationsEnabled: true,
      }),
    ).toBe('native')

    // Window hidden but system_notifications disabled -> none
    expect(
      decidePulseNoticeChannel(notice, {
        isWindowAway: true,
        activeConversationId: 'conv_other',
        systemNotificationsEnabled: false,
      }),
    ).toBe('none')

    // Window hidden and system_notifications still unknown (`null`) -> none
    expect(
      decidePulseNoticeChannel(notice, {
        isWindowAway: true,
        activeConversationId: 'conv_other',
        systemNotificationsEnabled: null,
      }),
    ).toBe('none')

    // 2. Window visible and Pulse chat NOT open -> toast
    expect(
      decidePulseNoticeChannel(notice, {
        isWindowAway: false,
        activeConversationId: 'conv_other',
        systemNotificationsEnabled: true,
      }),
    ).toBe('toast')

    // 3. Window visible and Pulse chat open and visible -> none
    expect(
      decidePulseNoticeChannel(notice, {
        isWindowAway: false,
        activeConversationId: 'conv_1',
        liveVoiceOpen: false,
      }),
    ).toBe('none')

    // 4. Window visible, Pulse chat active, but liveVoiceOpen covers the chat -> toast
    expect(
      decidePulseNoticeChannel(notice, {
        isWindowAway: false,
        activeConversationId: 'conv_1',
        liveVoiceOpen: true,
      }),
    ).toBe('toast')
  })

  it('deduplicates by message_id across bounded Set + sessionStorage and never dispatches both channels', () => {
    const dedup = createPulseNoticeDeduplicator({ maxEntries: 8 })
    const notifyNative = vi.fn(() => true)
    const emitToast = vi.fn()
    const nowMs = Date.now()
    const nowIso = new Date(nowMs).toISOString()

    const parsed = parsePulseMessageNotice('pulse.message.delivered', {
      pulse_id: 'p1',
      pulse_name: 'Ameixa',
      conversation_id: 'conv_p1',
      message_id: 'msg_dup_1',
      preview: 'Primeira entrega',
      kind: 'proactive',
      occurred_at: nowIso,
    })!

    const firstResult = dispatchPulseMessageNotice(parsed, {
      deduplicator: dedup,
      nowMs,
      isWindowAway: true,
      activeConversationId: null,
      systemNotificationsEnabled: true,
      notifyNative,
      emitToastEvent: emitToast,
    })
    expect(firstResult).toBe('native')
    expect(notifyNative).toHaveBeenCalledTimes(1)
    expect(notifyNative).toHaveBeenCalledWith(
      expect.objectContaining({
        conversationId: 'conv_p1',
        tag: 'orin:pulse:msg:msg_dup_1',
      }),
    )
    expect(emitToast).not.toHaveBeenCalled()

    // Rehydrated deduplicator from sessionStorage drops a duplicate (e.g. fallback initiative event)
    const rehydrated = createPulseNoticeDeduplicator({ maxEntries: 8 })
    expect(window.sessionStorage.getItem(PULSE_SEEN_STORAGE_KEY)).toContain('msg_dup_1')

    const secondResult = dispatchPulseMessageNotice(parsed, {
      deduplicator: rehydrated,
      nowMs,
      isWindowAway: false,
      activeConversationId: null,
      notifyNative,
      emitToastEvent: emitToast,
    })
    expect(secondResult).toBe('duplicate')
    expect(notifyNative).toHaveBeenCalledTimes(1)
    expect(emitToast).not.toHaveBeenCalled()
  })

  it('deduplicates pulse.message.delivered followed by pulse.initiative.created carrying the same message_id', () => {
    const dedup = createPulseNoticeDeduplicator({ maxEntries: 16 })
    const notifyNative = vi.fn(() => true)
    const emitToast = vi.fn()
    const nowMs = Date.now()
    const nowIso = new Date(nowMs).toISOString()

    const delivered = parsePulseMessageNotice('pulse.message.delivered', {
      pulse_id: 'pulse_obj',
      pulse_name: 'Ameixa',
      conversation_id: 'conv_obj',
      message_id: 'msg_obj_1',
      preview: 'Checagem de objetivo concluída.',
      kind: 'task_report',
      occurred_at: nowIso,
    })!

    expect(
      dispatchPulseMessageNotice(delivered, {
        deduplicator: dedup,
        nowMs,
        isWindowAway: true,
        systemNotificationsEnabled: true,
        notifyNative,
        emitToastEvent: emitToast,
      }),
    ).toBe('native')
    expect(notifyNative).toHaveBeenCalledTimes(1)

    // Backend objective-check `pulse.initiative.created` includes `message_id` and `conversation_id`
    const trailingInitiative = parsePulseMessageNotice('pulse.initiative.created', {
      created_at: nowIso,
      pulse_id: 'pulse_obj',
      payload: {
        initiative_id: 'init_obj_99',
        message_id: 'msg_obj_1',
        conversation_id: 'conv_obj',
        occurred_at: nowIso,
        kind: 'discovery',
        state: 'ready',
        objective_id: 'obj_1',
        title: 'Checagem de objetivo concluída.',
      },
    })!

    const secondResult = dispatchPulseMessageNotice(trailingInitiative, {
      deduplicator: dedup,
      nowMs: nowMs + 450,
      isWindowAway: true,
      systemNotificationsEnabled: true,
      notifyNative,
      emitToastEvent: emitToast,
    })
    expect(secondResult).toBe('duplicate')
    expect(notifyNative).toHaveBeenCalledTimes(1)
    expect(emitToast).not.toHaveBeenCalled()
  })

  it('coalesces two messages from the same Pulse within 10s into one toast with counter and caps stack at 3', () => {
    const baseTime = 1_700_000_000_000
    const mkNotice = (id: string, pulseId: string, preview: string) =>
      parsePulseMessageNotice('pulse.message.delivered', {
        pulse_id: pulseId,
        pulse_name: `Pulse ${pulseId}`,
        conversation_id: `conv_${pulseId}`,
        message_id: id,
        preview,
        kind: 'proactive',
      })!

    let stack = upsertPulseToastStack([], mkNotice('m1', 'p1', 'Msg 1'), baseTime)
    expect(stack).toHaveLength(1)
    expect(stack[0].count).toBe(1)

    // Same Pulse within 10s -> coalesced into 1 item with count = 2 and latest preview
    stack = upsertPulseToastStack(
      stack,
      mkNotice('m2', 'p1', 'Msg 2'),
      baseTime + PULSE_TOAST_COALESCE_WINDOW_MS - 1_000,
    )
    expect(stack).toHaveLength(1)
    expect(stack[0].count).toBe(2)
    expect(stack[0].preview).toBe('Msg 2')

    // Different Pulses push onto top, capped at max 3 (newest at index 0)
    stack = upsertPulseToastStack(stack, mkNotice('m3', 'p2', 'From P2'), baseTime + 12_000)
    stack = upsertPulseToastStack(stack, mkNotice('m4', 'p3', 'From P3'), baseTime + 13_000)
    stack = upsertPulseToastStack(stack, mkNotice('m5', 'p4', 'From P4'), baseTime + 14_000)

    expect(stack).toHaveLength(3)
    expect(stack.map((t) => t.pulseId)).toEqual(['p4', 'p3', 'p2'])
  })
})
