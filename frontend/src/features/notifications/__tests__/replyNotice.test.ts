import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { noticeForEvent } from '../agentNotices'
import {
  createConversationNoticeScheduler,
  NOTICE_DEDUP_WINDOW_MS,
  REPLY_SETTLE_MS,
} from '../replyNotice'
import { conversationNoticeTag, notifySystem } from '../systemNotify'

describe('replyNotice e notificações por conversa (R-13)', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    vi.setSystemTime(new Date('2026-12-01T12:00:00.000Z'))
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  it('gera tags distintas por conversa (conv-1 vs conv-2) no Electron e no navegador', () => {
    const notifyCodeMode = vi.fn(async () => true)
    ;(window as { orinDesktop?: unknown }).orinDesktop = { notifyCodeMode }

    expect(conversationNoticeTag('conv-1')).toBe('orin:conv:conv-1')
    expect(conversationNoticeTag('conv-2')).toBe('orin:conv:conv-2')

    expect(
      notifySystem({
        title: 'Orin respondeu',
        body: 'Primeira conversa pronta.',
        kind: 'done',
        sound: false,
        conversationId: 'conv-1',
        projectId: 'proj_abc',
      }),
    ).toBe(true)

    expect(
      notifySystem({
        title: 'Orin respondeu',
        body: 'Segunda conversa pronta.',
        kind: 'done',
        sound: false,
        conversationId: 'conv-2',
      }),
    ).toBe(true)

    expect(notifyCodeMode).toHaveBeenNthCalledWith(1, {
      title: 'Orin respondeu',
      body: 'Primeira conversa pronta.',
      silent: false,
      tag: 'orin:conv:conv-1',
      conversationId: 'conv-1',
      projectId: 'proj_abc',
    })
    expect(notifyCodeMode).toHaveBeenNthCalledWith(2, {
      title: 'Orin respondeu',
      body: 'Segunda conversa pronta.',
      silent: false,
      tag: 'orin:conv:conv-2',
      conversationId: 'conv-2',
    })

    // Modo navegador: usa tag por conversa e dispara onClick ao clicar
    delete (window as { orinDesktop?: unknown }).orinDesktop
    type FakeNotificationOptions = { body?: string; tag?: string; silent?: boolean }
    const instances: Array<{ title: string; options: FakeNotificationOptions; onclick: (() => void) | null; close: ReturnType<typeof vi.fn> }> = []
    class FakeNotification {
      static permission: 'granted' | 'denied' | 'default' = 'granted'
      onclick: (() => void) | null = null
      close = vi.fn()
      constructor(title: string, options: FakeNotificationOptions = {}) {
        instances.push({ title, options, onclick: null, close: this.close })
        const entry = instances[instances.length - 1]
        Object.defineProperty(this, 'onclick', {
          get: () => entry.onclick,
          set: (fn: (() => void) | null) => {
            entry.onclick = fn
          },
        })
      }
    }
    vi.stubGlobal('Notification', FakeNotification)
    const focusSpy = vi.spyOn(window, 'focus').mockImplementation(() => undefined)
    const onClick = vi.fn()

    expect(
      notifySystem({
        title: 'Orin',
        body: 'Mensagem de push.',
        conversationId: 'conv-browser-1',
        onClick,
      }),
    ).toBe(true)

    expect(instances).toHaveLength(1)
    expect(instances[0].options.tag).toBe('orin:conv:conv-browser-1')
    instances[0].onclick?.()
    expect(focusSpy).toHaveBeenCalledTimes(1)
    expect(onClick).toHaveBeenCalledTimes(1)
    expect(instances[0].close).toHaveBeenCalledTimes(1)
  })

  it('aguarda REPLY_SETTLE_MS (1500 ms) pós-turno e dispara quando continua ausente sem pendência', () => {
    const dispatch = vi.fn(() => true)
    const scheduler = createConversationNoticeScheduler({
      dispatch,
      isAway: () => true,
      hasPendingAttention: () => false,
    })

    scheduler.scheduleCompletion('conv-1', {
      title: 'Orin respondeu',
      body: 'A resposta está pronta.',
      kind: 'done',
      conversationId: 'conv-1',
    })

    vi.advanceTimersByTime(REPLY_SETTLE_MS - 1)
    expect(dispatch).not.toHaveBeenCalled()

    vi.advanceTimersByTime(1)
    expect(dispatch).toHaveBeenCalledTimes(1)
    expect(dispatch).toHaveBeenCalledWith(
      expect.objectContaining({
        conversationId: 'conv-1',
        body: 'A resposta está pronta.',
      }),
    )
    scheduler.dispose()
  })

  it('cancela notificação pós-turno se chegar atenção pendente ou retorno de foco antes de 1500 ms', () => {
    let away = true
    let pending = false
    const dispatch = vi.fn(() => true)
    const scheduler = createConversationNoticeScheduler({
      dispatch,
      isAway: () => away,
      hasPendingAttention: () => pending,
    })

    // Caso 1: chega pendência antes do vencimento
    scheduler.scheduleCompletion('conv-1', {
      title: 'Orin respondeu',
      body: 'A resposta está pronta.',
      kind: 'done',
      conversationId: 'conv-1',
    })
    vi.advanceTimersByTime(700)
    pending = true
    vi.advanceTimersByTime(1000)
    expect(dispatch).not.toHaveBeenCalled()

    // Caso 2: janela volta a ter foco antes de 1500 ms
    pending = false
    scheduler.scheduleCompletion('conv-2', {
      title: 'Orin respondeu',
      body: 'Segunda resposta pronta.',
      kind: 'done',
      conversationId: 'conv-2',
    })
    vi.advanceTimersByTime(500)
    away = false
    vi.advanceTimersByTime(1500)
    expect(dispatch).not.toHaveBeenCalled()

    // Caso 3: cancelConversation explícito (foco/visibilitychange ou novo turn.started)
    away = true
    scheduler.scheduleCompletion('conv-3', {
      title: 'Orin respondeu',
      body: 'Terceira resposta pronta.',
      kind: 'done',
      conversationId: 'conv-3',
    })
    vi.advanceTimersByTime(400)
    scheduler.cancelConversation('conv-3')
    vi.advanceTimersByTime(2000)
    expect(dispatch).not.toHaveBeenCalled()

    // Caso 4: notifyAttention cancela timer de conclusão pendente e dispara atenção imediatamente
    scheduler.scheduleCompletion('conv-4', {
      title: 'Orin respondeu',
      body: 'Quarta resposta pronta.',
      kind: 'done',
      conversationId: 'conv-4',
    })
    vi.advanceTimersByTime(500)
    expect(
      scheduler.notifyAttention('conv-4', {
        title: 'Orin precisa da sua permissão',
        body: 'Autorize o uso da ferramenta bash para continuar.',
        kind: 'attention',
        conversationId: 'conv-4',
      }),
    ).toBe(true)
    vi.advanceTimersByTime(2000)
    expect(dispatch).toHaveBeenCalledTimes(1)
    expect(dispatch).toHaveBeenCalledWith(expect.objectContaining({ kind: 'attention' }))

    scheduler.dispose()
  })

  it('deduplica notificações com mesmo identificador estável na mesma conversa dentro de 30 s e não deduplica sem identificador estável', () => {
    const dispatch = vi.fn(() => true)
    const scheduler = createConversationNoticeScheduler({
      dispatch,
      isAway: () => true,
      hasPendingAttention: () => false,
    })

    // Com identificador estável (requestId): deduplica na mesma conversa dentro de 30 s
    expect(
      scheduler.notifyAttention('conv-1', {
        title: 'Orin precisa da sua permissão',
        body: 'Autorize bash agora.',
        kind: 'attention',
        eventType: 'tool.permission_required',
        requestId: 'req-same',
        conversationId: 'conv-1',
      }),
    ).toBe(true)

    expect(
      scheduler.notifyAttention('conv-1', {
        title: 'Orin precisa da sua permissão',
        body: 'Autorize bash agora.',
        kind: 'attention',
        eventType: 'tool.permission_required',
        requestId: 'req-same',
        conversationId: 'conv-1',
      }),
    ).toBe(false)

    // Mesmo requestId em outra conversa NÃO é bloqueado
    expect(
      scheduler.notifyAttention('conv-2', {
        title: 'Orin precisa da sua permissão',
        body: 'Autorize bash agora.',
        kind: 'attention',
        eventType: 'tool.permission_required',
        requestId: 'req-same',
        conversationId: 'conv-2',
      }),
    ).toBe(true)

    expect(dispatch).toHaveBeenCalledTimes(2)

    // Após 30 s, a mesma conversa pode notificar novamente
    vi.advanceTimersByTime(NOTICE_DEDUP_WINDOW_MS + 1)
    expect(
      scheduler.notifyAttention('conv-1', {
        title: 'Orin precisa da sua permissão',
        body: 'Autorize bash agora.',
        kind: 'attention',
        eventType: 'tool.permission_required',
        requestId: 'req-same',
        conversationId: 'conv-1',
      }),
    ).toBe(true)
    expect(dispatch).toHaveBeenCalledTimes(3)

    // Sem identificador estável: NÃO deduplica (notificar a mais é aceitável; perder não é)
    expect(
      scheduler.notifyAttention('conv-1', {
        title: 'O Orin está esperando você',
        body: 'Há uma pergunta para você responder na conversa.',
        kind: 'attention',
        eventType: 'turn.waiting_user',
        conversationId: 'conv-1',
      }),
    ).toBe(true)
    expect(
      scheduler.notifyAttention('conv-1', {
        title: 'O Orin está esperando você',
        body: 'Há uma pergunta para você responder na conversa.',
        kind: 'attention',
        eventType: 'turn.waiting_user',
        conversationId: 'conv-1',
      }),
    ).toBe(true)
    expect(dispatch).toHaveBeenCalledTimes(5)

    scheduler.dispose()
  })

  it('repassa conversationId/projectId/tag em noticeForEvent e notification.pushed e suprime done com pendência', () => {
    const notifyCodeMode = vi.fn(async () => true)
    ;(window as { orinDesktop?: unknown }).orinDesktop = { notifyCodeMode }
    const now = Date.now()
    const occurredAt = new Date(now - 500).toISOString()

    // Com hasPendingAttention=true, turn.completed é suprimido
    expect(
      noticeForEvent(
        { type: 'turn.completed', eventId: 'evt-done-suppressed', turnId: 't-1', occurredAt },
        { away: true, now, conversationId: 'conv_123', projectId: 'proj_9', hasPendingAttention: true },
      ),
    ).toBeNull()

    // Sem pendência, propaga conversationId, projectId, eventType, turnId e dedupId
    const doneNotice = noticeForEvent(
      { type: 'turn.completed', eventId: 'evt-done-ok', turnId: 't-1', occurredAt },
      { away: true, now, conversationId: 'conv_123', projectId: 'proj_9', hasPendingAttention: false },
    )
    expect(doneNotice).toEqual({
      kind: 'done',
      title: 'Orin respondeu',
      body: 'A resposta está pronta.',
      conversationId: 'conv_123',
      projectId: 'proj_9',
      eventType: 'turn.completed',
      turnId: 't-1',
      dedupId: 'done:t-1',
    })

    notifySystem({ ...doneNotice!, sound: false })
    expect(notifyCodeMode).toHaveBeenCalledWith({
      title: 'Orin respondeu',
      body: 'A resposta está pronta.',
      silent: false,
      tag: 'orin:conv:conv_123',
      conversationId: 'conv_123',
      projectId: 'proj_9',
    })

    // notification.pushed também encaminha conversationId, projectId e tag
    notifySystem({
      title: 'Orin',
      body: 'Build finalizada.',
      conversationId: 'conv_123',
      projectId: 'proj_9',
    })
    expect(notifyCodeMode).toHaveBeenLastCalledWith({
      title: 'Orin',
      body: 'Build finalizada.',
      tag: 'orin:conv:conv_123',
      conversationId: 'conv_123',
      projectId: 'proj_9',
    })
  })

  it('não funde turnos curtos consecutivos nem pedidos de permissão distintos dentro de 30 s, mas deduplica o mesmo evento (B-02)', () => {
    let nowMs = 100_000
    const dispatched: Array<{ title: string; body: string; turnId?: string | null; requestId?: string | null }> = []
    const scheduler = createConversationNoticeScheduler({
      dispatch: (n) => {
        dispatched.push({ title: n.title, body: n.body, turnId: n.turnId, requestId: n.requestId })
        return true
      },
      isAway: () => true,
      hasPendingAttention: () => false,
      now: () => nowMs,
    })
    const shownIds = new Set<string>()

    // 2 turnos curtos consecutivos na mesma conversa em menos de 30 s
    const done1 = noticeForEvent(
      { type: 'turn.completed', eventId: 'e1', turnId: 't1', occurredAt: new Date(nowMs).toISOString() },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_1' },
    )
    scheduler.scheduleCompletion('conv_1', done1!)
    vi.advanceTimersByTime(REPLY_SETTLE_MS)
    nowMs += REPLY_SETTLE_MS
    expect(dispatched).toHaveLength(1)

    // Reemissão do MESMO turno t1 dentro de 30 s é deduplicada
    nowMs += 3_000
    scheduler.scheduleCompletion('conv_1', done1!)
    vi.advanceTimersByTime(REPLY_SETTLE_MS)
    nowMs += REPLY_SETTLE_MS
    expect(dispatched).toHaveLength(1)

    // Novo turno t2 na mesma conversa 10 s depois NÃO é deduplicado
    nowMs += 5_000
    scheduler.cancelConversation('conv_1')
    const done2 = noticeForEvent(
      { type: 'turn.completed', eventId: 'e2', turnId: 't2', occurredAt: new Date(nowMs).toISOString() },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_1' },
    )
    scheduler.scheduleCompletion('conv_1', done2!)
    vi.advanceTimersByTime(REPLY_SETTLE_MS)
    nowMs += REPLY_SETTLE_MS
    expect(dispatched).toHaveLength(2)

    // 2 pedidos distintos de permissão para a mesma ferramenta bash em menos de 30 s
    const p1 = noticeForEvent(
      {
        type: 'tool.permission_required',
        eventId: 'p1',
        turnId: 't3',
        toolPermission: { requestId: 'req-1', toolName: 'bash', state: 'pending' },
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_2' },
    )
    expect(scheduler.notifyAttention('conv_2', p1!)).toBe(true)
    // Reentrega do mesmo pedido req-1 é deduplicada
    expect(scheduler.notifyAttention('conv_2', p1!)).toBe(false)

    nowMs += 10_000
    const p2 = noticeForEvent(
      {
        type: 'tool.permission_required',
        eventId: 'p2',
        turnId: 't3',
        toolPermission: { requestId: 'req-2', toolName: 'bash', state: 'pending' },
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_2' },
    )
    expect(scheduler.notifyAttention('conv_2', p2!)).toBe(true)

    // code_mode.decision_required já resolvido não gera notificação
    expect(
      noticeForEvent(
        {
          type: 'code_mode.decision_required',
          eventId: 'dec-resolved',
          turnId: 't3',
          toolPermission: { requestId: 'req-2', toolName: 'bash', state: 'allowed' },
          occurredAt: new Date(nowMs).toISOString(),
        },
        { away: true, now: nowMs, shownIds, conversationId: 'conv_2' },
      ),
    ).toBeNull()

    scheduler.dispose()
  })

  it('não descarta 2ª pergunta in_turn, 2º subagente esperando ou 2ª decisão com permission_request_id no mesmo turno (B-02 R2)', () => {
    let nowMs = 200_000
    const dispatched: Array<{ title: string; body: string; dedupId?: string | null }> = []
    const scheduler = createConversationNoticeScheduler({
      dispatch: (n) => {
        dispatched.push({ title: n.title, body: n.body, dedupId: n.dedupId })
        return true
      },
      isAway: () => true,
      hasPendingAttention: () => false,
      now: () => nowMs,
    })
    const shownIds = new Set<string>()

    // 1. Duas perguntas in_turn no mesmo turno sem question_id (não deduplica)
    const q1 = noticeForEvent(
      {
        type: 'turn.waiting_user',
        eventId: 'ev-q1',
        turnId: 'turn-1',
        payload: { in_turn: true },
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_r2' },
    )
    expect(scheduler.notifyAttention('conv_r2', q1!)).toBe(true)

    nowMs += 10_000
    const q2 = noticeForEvent(
      {
        type: 'turn.waiting_user',
        eventId: 'ev-q2',
        turnId: 'turn-1',
        payload: { in_turn: true },
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_r2' },
    )
    expect(scheduler.notifyAttention('conv_r2', q2!)).toBe(true)

    // 1b. Perguntas com question_id estável deduplicam o mesmo id e liberam ids distintos
    const qId1 = noticeForEvent(
      {
        type: 'turn.waiting_user',
        eventId: 'ev-qid-1',
        turnId: 'turn-1',
        payload: { in_turn: true, question_id: 'q-stable-1' },
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_r2' },
    )
    expect(scheduler.notifyAttention('conv_r2', qId1!)).toBe(true)
    expect(scheduler.notifyAttention('conv_r2', qId1!)).toBe(false)

    const qId2 = noticeForEvent(
      {
        type: 'turn.waiting_user',
        eventId: 'ev-qid-2',
        turnId: 'turn-1',
        payload: { in_turn: true, question_id: 'q-stable-2' },
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_r2' },
    )
    expect(scheduler.notifyAttention('conv_r2', qId2!)).toBe(true)

    // 2. Dois subagentes distintos aguardando no mesmo turnId
    const sub1 = noticeForEvent(
      {
        type: 'turn.waiting_user',
        eventId: 'ev-sub1',
        turnId: 'turn-2',
        agentId: 'agent:sub-1',
        parentAgentId: 'agent:main',
        agentName: 'researcher',
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_r2' },
    )
    expect(scheduler.notifyAttention('conv_r2', sub1!)).toBe(true)
    // Reentrega do mesmo subagente no mesmo turno deduplica
    expect(scheduler.notifyAttention('conv_r2', sub1!)).toBe(false)

    nowMs += 2_000
    const sub2 = noticeForEvent(
      {
        type: 'turn.waiting_user',
        eventId: 'ev-sub2',
        turnId: 'turn-2',
        agentId: 'agent:sub-2',
        parentAgentId: 'agent:main',
        agentName: 'coder',
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_r2' },
    )
    expect(scheduler.notifyAttention('conv_r2', sub2!)).toBe(true)

    // 3. Duas decisões code_mode.decision_required com payload.permission_request_id distinto no mesmo turno
    const d1 = noticeForEvent(
      {
        type: 'code_mode.decision_required',
        eventId: 'ev-d1',
        turnId: 'turn-3',
        payload: { permission_request_id: 'perm_req_1', tool_name: 'bash' },
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_r2' },
    )
    expect(scheduler.notifyAttention('conv_r2', d1!)).toBe(true)
    expect(scheduler.notifyAttention('conv_r2', d1!)).toBe(false)

    nowMs += 2_000
    const d2 = noticeForEvent(
      {
        type: 'code_mode.decision_required',
        eventId: 'ev-d2',
        turnId: 'turn-3',
        payload: { permission_request_id: 'perm_req_2', tool_name: 'bash' },
        occurredAt: new Date(nowMs).toISOString(),
      },
      { away: true, now: nowMs, shownIds, conversationId: 'conv_r2' },
    )
    expect(scheduler.notifyAttention('conv_r2', d2!)).toBe(true)

    expect(dispatched).toHaveLength(8)
    scheduler.dispose()
  })
})
