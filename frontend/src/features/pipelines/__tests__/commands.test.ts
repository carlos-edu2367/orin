import { describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../../api/client'
import { BUILTIN_COMMANDS, findBuiltin, parseSlash } from '../../commands/builtins'
import { moreCommandHandlers } from '../../commands/moreCommands'
import { chatCommandHandlers } from '../../commands/useChatCommands'
import type { GoalStatus } from '../../../api/pipelines'
import { STOP_REASON_LABEL, stopReasonText } from '../format'
import {
  composeGoalFirstMessage, extractTrailingGoal, goalStartedText, goalSummaryLines, parseGoalArgs, parsePipelineArgs,
  parseTokenAmount, pipelineCommandHandlers, pipelineFormPath,
} from '../pipelineCommands'

function jsonResponse(status: number, body: unknown): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function setup(fetchImpl: ReturnType<typeof vi.fn>, conversationId: string | null = 'conv-1') {
  const notify = vi.fn()
  const openInfo = vi.fn()
  const navigate = vi.fn()
  const send = vi.fn().mockResolvedValue(undefined)
  const client = new ApiClient({ baseUrl: 'http://localhost', fetchImpl: fetchImpl as unknown as typeof fetch })
  const handlers = moreCommandHandlers({ client, conversationId: conversationId ?? undefined, navigate, send, notify, openInfo })
  return { handlers, notify, openInfo, navigate, send }
}

describe('built-in registration', () => {
  it('lists /goal, /pipeline and /pipelines with a handler, so the picker offers them', () => {
    const { handlers } = setup(vi.fn())
    for (const name of ['goal', 'pipeline', 'pipelines']) {
      expect(BUILTIN_COMMANDS.some((command) => command.name === name)).toBe(true)
      expect(findBuiltin(name)).not.toBeNull()
      expect(typeof handlers[name]).toBe('function')
    }
    const chat = chatCommandHandlers({
      client: new ApiClient({ baseUrl: 'http://localhost', fetchImpl: vi.fn() }), conversationId: 'c', messages: [], title: '', modelId: '',
      provider: '', permissionMode: '', mode: 'chat', workspacePath: null, navigate: vi.fn(), send: vi.fn(), reload: vi.fn(), notify: vi.fn(),
      openInfo: vi.fn(), openPreferences: vi.fn(), openModelPicker: vi.fn(), setPermissionMode: vi.fn(),
    })
    expect(typeof chat.goal).toBe('function')
    expect(typeof chat.pipeline).toBe('function')
    expect(typeof chat.pipelines).toBe('function')
  })

  it('parses the slash text the composer sends', () => {
    expect(parseSlash('/goal escrever os testes --max-tokens 50000')).toEqual({ name: 'goal', args: 'escrever os testes --max-tokens 50000' })
  })
})

describe('/goal parsing', () => {
  it('reads the objective and --max-tokens, wherever the flag is', () => {
    expect(parseGoalArgs('corrigir os testes que falham --max-tokens 50000')).toEqual({ kind: 'start', objective: 'corrigir os testes que falham', maxTokens: 50000 })
    expect(parseGoalArgs('--max-tokens=2.000.000 migrar tudo')).toEqual({ kind: 'start', objective: 'migrar tudo', maxTokens: 2_000_000 })
    expect(parseGoalArgs('migrar tudo')).toEqual({ kind: 'start', objective: 'migrar tudo', maxTokens: null })
  })

  it('reads the sub-commands', () => {
    expect(parseGoalArgs('status')).toEqual({ kind: 'status' })
    expect(parseGoalArgs('clear')).toEqual({ kind: 'clear' })
    expect(parseGoalArgs('resume')).toEqual({ kind: 'resume', maxTokens: null })
    expect(parseGoalArgs('resume --max-tokens 400000')).toEqual({ kind: 'resume', maxTokens: 400000 })
    // a longer sentence that begins with a word is an objective, not a sub-command
    expect(parseGoalArgs('status page nova')).toEqual({ kind: 'start', objective: 'status page nova', maxTokens: null })
  })

  it('refuses a missing objective and a bad cap with the usage text', () => {
    expect(parseGoalArgs('').kind).toBe('error')
    expect(parseGoalArgs('--max-tokens 5000').kind).toBe('error')
    const low = parseGoalArgs('fazer algo --max-tokens 10')
    expect(low).toMatchObject({ kind: 'error' })
    expect(parseGoalArgs('fazer algo --max-tokens abc').kind).toBe('error')
    expect(parseGoalArgs('fazer algo --max-tokens').kind).toBe('error')
    expect(parseGoalArgs('fazer algo --budget').kind).toBe('error')
  })

  it('accepts --budget as a synonym of --max-tokens', () => {
    expect(parseGoalArgs('migrar tudo --budget 2M')).toEqual({ kind: 'start', objective: 'migrar tudo', maxTokens: 2_000_000 })
    expect(parseGoalArgs('--budget=500k migrar tudo')).toEqual({ kind: 'start', objective: 'migrar tudo', maxTokens: 500_000 })
    expect(parseGoalArgs('resume --budget 100k')).toEqual({ kind: 'resume', maxTokens: 100_000 })
  })

  it('reads the amounts a person types: 2M, 2m, 500k, 500K, 2.000.000, 2_000_000, 1,5M', () => {
    const cap = (text: string) => parseGoalArgs(`tarefa --max-tokens ${text}`)
    for (const [text, value] of [
      ['2M', 2_000_000], ['2m', 2_000_000], ['500k', 500_000], ['500K', 500_000], ['2.000.000', 2_000_000],
      ['2_000_000', 2_000_000], ['1,5M', 1_500_000], ['1.5m', 1_500_000], ['50000', 50_000], ['1000', 1000],
    ] as const) {
      expect(cap(text), text).toEqual({ kind: 'start', objective: 'tarefa', maxTokens: value })
    }
  })

  it('has no largest ceiling: 50.000.000 is accepted, while 999 is refused with the minimum', () => {
    expect(parseGoalArgs('tarefa --max-tokens 50.000.000')).toEqual({ kind: 'start', objective: 'tarefa', maxTokens: 50_000_000 })
    expect(parseGoalArgs('tarefa --max-tokens 9000000')).toEqual({ kind: 'start', objective: 'tarefa', maxTokens: 9_000_000 })
    const low = parseGoalArgs('tarefa --max-tokens 999')
    expect(low).toMatchObject({ kind: 'error' })
    expect((low as { message: string }).message).toMatch(/pelo menos 1\.000/)
    expect(parseGoalArgs('tarefa --budget 0.5k').kind).toBe('error')
  })

  it('parseTokenAmount returns null for text that is not an amount', () => {
    expect(parseTokenAmount('abc')).toBeNull()
    expect(parseTokenAmount('2x')).toBeNull()
    expect(parseTokenAmount('')).toBeNull()
    expect(parseTokenAmount('-5')).toBeNull()
    expect(parseTokenAmount('2M')).toBe(2_000_000)
  })
})

describe('/goal summary and result texts', () => {
  const base: GoalStatus = {
    runId: 'r1', state: 'running', stopReason: null, objective: 'migrar', maxTokens: 300_000, usedTokens: 1000, windowUsedTokens: 1000,
    remainingTokens: 299_000, turns: 2, windowTurns: 2, lastUpdate: null, nextAttempt: null, idleNudges: 0, resumable: false, startedAt: null, finishedAt: null,
  }

  it('says "restam" with a ceiling and "sem teto" without one, and never mentions an evaluator', () => {
    const withCap = goalSummaryLines(base).join('\n')
    expect(withCap).toMatch(/1\.000 de 300\.000 · restam 299\.000/)
    const noCap = goalSummaryLines({ ...base, maxTokens: null, remainingTokens: null }).join('\n')
    expect(noCap).toMatch(/1\.000 usados \(sem teto\)/)
    expect(noCap).not.toMatch(/restam/)
    expect(`${withCap}\n${noCap}`).not.toMatch(/avali/i)
  })

  it('lists the next attempt, the idle nudges and the last UpdateGoal with its checklist', () => {
    const lines = goalSummaryLines({
      ...base,
      state: 'succeeded',
      stopReason: 'done',
      nextAttempt: { kind: 'backoff', errorCode: 'PROVIDER_UNAVAILABLE', attempt: 2, nextAttemptAt: '2026-12-09T15:30:00Z' },
      idleNudges: 2,
      lastUpdate: { status: 'complete', summary: 'Tudo migrado', checklist: [{ requirement: 'Testes passam', evidence: 'pytest: 120 passed' }], blocker: null, at: null, accepted: true },
    }).join('\n')
    expect(lines).toMatch(/Nova tentativa às \d{2}:\d{2} \(falha temporária PROVIDER_UNAVAILABLE, tentativa 2\)/)
    expect(lines).toMatch(/Cutucadas por inatividade: 2/)
    expect(lines).toMatch(/Último UpdateGoal \(concluído\): Tudo migrado/)
    expect(lines).toMatch(/- Testes passam: pytest: 120 passed/)
    expect(lines).toMatch(/o agente provou que concluiu/)
  })

  it('writes the start text with and without a ceiling', () => {
    expect(goalStartedText(null)).toMatch(/Sem teto de tokens/)
    expect(goalStartedText(null)).not.toMatch(/avali/i)
    expect(goalStartedText(2_000_000)).toMatch(/Teto de 2\.000\.000 tokens/)
  })

  it('has pt-BR text for every stop reason the backend can send, and none names an evaluator', () => {
    for (const reason of [
      'done', 'blocked', 'budget', 'unrecoverable', 'retry_exhausted', 'turn_failed', 'turn_cancelled', 'waiting_user',
      'reconciliation', 'send_failed', 'cleared', 'superseded', 'max_turns', 'no_progress', 'evaluator_failed',
    ]) {
      const text = stopReasonText(reason) ?? ''
      expect(STOP_REASON_LABEL[reason], reason).toBeTruthy()
      expect(text, reason).not.toMatch(/avaliador/i)
      expect(text, reason).not.toContain('_')
    }
    expect(stopReasonText('done')).toBe('o agente provou que concluiu')
  })
})

describe('/pipeline parsing', () => {
  it('reads the id and key=value pairs, with quoted values', () => {
    expect(parsePipelineArgs('implementar-verificar objetivo="criar a tela de login" testes=pytest')).toEqual({
      kind: 'open', pipelineId: 'implementar-verificar', inputs: { objetivo: 'criar a tela de login', testes: 'pytest' },
    })
    expect(parsePipelineArgs('pesquisa')).toEqual({ kind: 'open', pipelineId: 'pesquisa', inputs: {} })
  })

  it('refuses a missing id, a bad id and a pair without "="', () => {
    expect(parsePipelineArgs('').kind).toBe('error')
    expect(parsePipelineArgs('Pesquisa Maiúscula').kind).toBe('error')
    expect(parsePipelineArgs('pesquisa solto').kind).toBe('error')
    expect(parsePipelineArgs('pesquisa =x').kind).toBe('error')
  })

  it('builds the address that opens the form filled in', () => {
    const path = pipelineFormPath('conv-1', 'pesquisa', { tema: 'cota e custo' })
    const query = new URLSearchParams(path.split('?')[1])
    expect(path.startsWith('/pipelines?')).toBe(true)
    expect(query.get('conversation')).toBe('conv-1')
    expect(query.get('pipeline')).toBe('pesquisa')
    expect(query.get('run')).toBe('1')
    expect(query.get('in.tema')).toBe('cota e custo')
  })
})

describe('handlers', () => {
  it('shows the usage text and calls nothing when the argument is missing', async () => {
    const fetchImpl = vi.fn()
    const { handlers, notify, send, navigate } = setup(fetchImpl)
    await handlers.goal('')
    await handlers.pipeline('')
    expect(notify).toHaveBeenCalledTimes(2)
    expect(String(notify.mock.calls[0][0])).toMatch(/Uso: \/goal/)
    expect(String(notify.mock.calls[1][0])).toMatch(/Uso: \/pipeline/)
    expect(fetchImpl).not.toHaveBeenCalled()
    expect(send).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })

  it('/goal posts the objective and the cap, and never sends text to the model', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(202, { run_id: 'r1', turn_id: 't1', max_tokens: 50000 }))
    const { handlers, notify, send } = setup(fetchImpl)
    await handlers.goal('ajustar o layout --max-tokens 50000')
    expect(fetchImpl).toHaveBeenCalledTimes(1)
    const [url, init] = fetchImpl.mock.calls[0]
    expect(String(url)).toBe('http://localhost/v1/conversations/conv-1/goal')
    expect(init.method).toBe('POST')
    expect(JSON.parse(init.body)).toEqual({ objective: 'ajustar o layout', max_tokens: 50000 })
    expect(String(notify.mock.calls[0][0])).toMatch(/Objetivo iniciado/)
    expect(send).not.toHaveBeenCalled()
  })

  it('/goal explains a refusal in pt-BR', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(409, { error: { code: 'GOAL_ACTIVE', category: 'CONFLICT', message: 'x', retryable: false } }))
    const { handlers, notify } = setup(fetchImpl)
    await handlers.goal('mais um objetivo')
    expect(String(notify.mock.calls[0][0])).toMatch(/Já existe um objetivo ativo/)
  })

  it('/goal status opens the summary, and /goal clear and /goal resume call their routes', async () => {
    const goal = {
      run_id: 'r1', state: 'running', stop_reason: null, objective: 'migrar', max_tokens: 300000, used_tokens: 1000, window_used_tokens: 1000,
      remaining_tokens: 299000, turns: 2, window_turns: 2,
      last_update: { status: 'blocked', summary: 'faltam os testes', checklist: [], blocker: 'sem acesso ao banco de testes' },
      next_attempt: null, idle_nudges: 0, resumable: false, started_at: null, finished_at: null,
    }
    const fetchImpl = vi.fn().mockImplementation(async () => jsonResponse(200, { goal }))
    const { handlers, openInfo, notify } = setup(fetchImpl)
    await handlers.goal('status')
    expect(openInfo).toHaveBeenCalledTimes(1)
    expect(openInfo.mock.calls[0][0].lines.join(' ')).toMatch(/faltam os testes/)
    expect(openInfo.mock.calls[0][0].lines.join(' ')).toMatch(/Bloqueio: sem acesso ao banco de testes/)
    await handlers.goal('clear')
    await handlers.goal('resume --max-tokens 100000')
    const urls = fetchImpl.mock.calls.map((call) => `${call[1].method ?? 'GET'} ${String(call[0])}`)
    expect(urls).toEqual([
      'GET http://localhost/v1/conversations/conv-1/goal',
      'POST http://localhost/v1/conversations/conv-1/goal/clear',
      'POST http://localhost/v1/conversations/conv-1/goal/resume',
    ])
    expect(JSON.parse(fetchImpl.mock.calls[2][1].body)).toEqual({ max_tokens: 100000 })
    expect(notify).toHaveBeenCalledTimes(2)
  })

  it('/pipeline and /pipelines navigate instead of calling the API', async () => {
    const fetchImpl = vi.fn()
    const { handlers, navigate } = setup(fetchImpl)
    await handlers.pipeline('pesquisa tema="cota"')
    await handlers.pipelines('')
    expect(String(navigate.mock.calls[0][0])).toContain('pipeline=pesquisa')
    expect(String(navigate.mock.calls[0][0])).toContain('in.tema=cota')
    expect(navigate.mock.calls[1][0]).toBe('/pipelines?conversation=conv-1')
    expect(fetchImpl).not.toHaveBeenCalled()
  })

  it('/goal without a conversation says so', async () => {
    const fetchImpl = vi.fn()
    const { handlers, notify } = setup(fetchImpl, null)
    await handlers.goal('algo')
    expect(String(notify.mock.calls[0][0])).toMatch(/Abra uma conversa/)
    expect(fetchImpl).not.toHaveBeenCalled()
  })

  it('/goal without a ceiling says so, with no evaluator in the text', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(202, { run_id: 'r1', turn_id: 't1', max_tokens: null }))
    const { handlers, notify } = setup(fetchImpl)
    await handlers.goal('migrar tudo')
    expect(JSON.parse(fetchImpl.mock.calls[0][1].body)).toEqual({ objective: 'migrar tudo' })
    const text = String(notify.mock.calls[0][0])
    expect(text).toMatch(/Sem teto de tokens/)
    expect(text).toMatch(/UpdateGoal/)
    expect(text).not.toMatch(/avaliador/i)
  })

  it('/goal with a ceiling of 50.000.000 posts it as is', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(202, { run_id: 'r1', turn_id: 't1', max_tokens: 50_000_000 }))
    const { handlers, notify } = setup(fetchImpl)
    await handlers.goal('migrar tudo --budget 50M')
    expect(JSON.parse(fetchImpl.mock.calls[0][1].body)).toEqual({ objective: 'migrar tudo', max_tokens: 50_000_000 })
    expect(String(notify.mock.calls[0][0])).toMatch(/Teto de 50\.000\.000 tokens/)
  })

  it('/goal explains GOAL_MAX_TOKENS_INVALID with the minimum', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(422, { error: { code: 'GOAL_MAX_TOKENS_INVALID', category: 'VALIDATION', message: 'x', retryable: false } }))
    const { handlers, notify } = setup(fetchImpl)
    await handlers.goal('algo')
    expect(String(notify.mock.calls[0][0])).toMatch(/deve ser pelo menos 1\.000/)
  })
})

describe('/goal on the home screen (no conversation open)', () => {
  type Start = (goal: { objective: string; maxTokens: number | null }) => Promise<void>
  function homeSetup(startGoalConversation: Start) {
    const notify = vi.fn()
    const fetchImpl = vi.fn()
    const client = new ApiClient({ baseUrl: 'http://localhost', fetchImpl: fetchImpl as unknown as typeof fetch })
    const handlers = pipelineCommandHandlers({ client, navigate: vi.fn(), notify, openInfo: vi.fn(), startGoalConversation })
    return { handlers, notify, fetchImpl }
  }

  it('hands the objective and the ceiling to the creation of the conversation, and calls no goal route', async () => {
    const start = vi.fn<Start>().mockResolvedValue(undefined)
    const { handlers, notify, fetchImpl } = homeSetup(start)
    await handlers.goal('escrever os testes --budget 500k')
    expect(start).toHaveBeenCalledWith({ objective: 'escrever os testes', maxTokens: 500_000 })
    expect(notify).not.toHaveBeenCalled()
    expect(fetchImpl).not.toHaveBeenCalled()
  })

  it('status, clear and resume still ask for a conversation', async () => {
    const start = vi.fn<Start>()
    const { handlers, notify } = homeSetup(start)
    for (const sub of ['status', 'clear', 'resume']) await handlers.goal(sub)
    expect(start).not.toHaveBeenCalled()
    expect(notify.mock.calls.map((call) => String(call[0]))).toEqual([
      'Abra uma conversa para usar o /goal status.',
      'Abra uma conversa para usar o /goal clear.',
      'Abra uma conversa para usar o /goal resume.',
    ])
  })

  it('reports a bad ceiling without creating anything', async () => {
    const start = vi.fn<Start>()
    const { handlers, notify } = homeSetup(start)
    await handlers.goal('algo --max-tokens 10')
    expect(start).not.toHaveBeenCalled()
    expect(String(notify.mock.calls[0][0])).toMatch(/pelo menos 1\.000/)
  })
})

describe('trailing /goal extraction in multi-line prompts', () => {
  it('extracts a trailing /goal line while preserving all prior prompt lines', () => {
    const prompt = [
      'C:\\Users\\carlos\\Documents\\projetos\\kinoby\\docs\\qualidade-producoes\\README.md',
      '',
      'leia e vamos implementar as 3 fases com loops de implementador - red team.',
      '',
      'quando finalizar, pode dar push pra main tanto dos docs quanto das atualizações que fizer.',
      '/goal sua meta é finalizar as 3 fases com aprovação de red team.',
    ].join('\n')
    const extracted = extractTrailingGoal(prompt)
    expect(extracted).toEqual({
      args: 'sua meta é finalizar as 3 fases com aprovação de red team.',
      promptPrefix: [
        'C:\\Users\\carlos\\Documents\\projetos\\kinoby\\docs\\qualidade-producoes\\README.md',
        '',
        'leia e vamos implementar as 3 fases com loops de implementador - red team.',
        '',
        'quando finalizar, pode dar push pra main tanto dos docs quanto das atualizações que fizer.',
      ].join('\n'),
    })
    expect(composeGoalFirstMessage(extracted!.promptPrefix, extracted!.args)).toContain('README.md')
    expect(composeGoalFirstMessage(extracted!.promptPrefix, extracted!.args)).toContain('sua meta é finalizar as 3 fases')
  })

  it('supports flags and trailing blank lines on the final /goal line', () => {
    const extracted = extractTrailingGoal('Implemente o módulo X.\n  /goal terminar X --budget 500k\n\n')
    expect(extracted).toEqual({ args: 'terminar X --budget 500k', promptPrefix: 'Implemente o módulo X.' })
    expect(parseGoalArgs(extracted!.args)).toEqual({ kind: 'start', objective: 'terminar X', maxTokens: 500_000 })
  })

  it('extracts an invalid ceiling on a trailing /goal line so the error is surfaced instead of silently dropped', () => {
    const extracted = extractTrailingGoal('Leia o plano.\n/goal terminar tudo --budget 10')
    expect(extracted).toEqual({ args: 'terminar tudo --budget 10', promptPrefix: 'Leia o plano.' })
    expect(parseGoalArgs(extracted!.args).kind).toBe('error')
  })

  it('ignores leading /goal, fenced code blocks, mid-text /goal, multiple /goal lines, inline mentions and sub-commands', () => {
    expect(extractTrailingGoal('/goal só no início')).toBeNull()
    expect(extractTrailingGoal('Veja a conversa usando /goal fazer algo')).toBeNull()
    expect(extractTrailingGoal('Contexto\n```\n/goal dentro do bloco\n```')).toBeNull()
    expect(extractTrailingGoal('Contexto\n~~~\n/goal dentro de til\n~~~')).toBeNull()
    expect(extractTrailingGoal('O usuário rodou:\n/goal fazer X\nmas parou no meio.')).toBeNull()
    expect(extractTrailingGoal('Exemplos:\n/goal fazer A\n/goal fazer B')).toBeNull()
    expect(extractTrailingGoal('Contexto\n/goal status')).toBeNull()
    expect(extractTrailingGoal('Contexto\n/goal clear')).toBeNull()
    expect(extractTrailingGoal('Contexto\n/goal resume')).toBeNull()
    expect(extractTrailingGoal('Contexto\n/goal')).toBeNull()
  })

  it('posts both objective and full first message when goalPromptPrefix is provided in a chat', async () => {
    const fetchImpl = vi.fn().mockResolvedValue(jsonResponse(202, { run_id: 'r1', turn_id: 't1', max_tokens: null }))
    const notify = vi.fn()
    const client = new ApiClient({ baseUrl: 'http://localhost', fetchImpl: fetchImpl as unknown as typeof fetch })
    const handlers = pipelineCommandHandlers({
      client,
      conversationId: 'conv-1',
      navigate: vi.fn(),
      notify,
      openInfo: vi.fn(),
      goalPromptPrefix: 'Leia docs/README.md e implemente tudo.',
    })
    await handlers.goal('finalizar as 3 fases --budget 2M')
    expect(fetchImpl).toHaveBeenCalledTimes(1)
    expect(JSON.parse(fetchImpl.mock.calls[0][1].body)).toEqual({
      objective: 'finalizar as 3 fases',
      max_tokens: 2_000_000,
      message: 'Leia docs/README.md e implemente tudo.\n\nfinalizar as 3 fases',
    })
  })
})
