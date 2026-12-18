'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const {
  createRecoveryTracker,
  decideCrashAction,
  isIgnorableLoadError,
  isValidNotificationTag,
  sanitizeDeepLinkTarget,
  shouldRecoverChildProcessGone,
} = require('../electron/recovery.cjs')

test('createRecoveryTracker: 1a falha faz reload, 2a na janela abre dialog, apos janela volta a reload', () => {
  let nowValue = 10_000
  const tracker = createRecoveryTracker({
    maxAutoReloads: 1,
    windowMs: 60_000,
    now: () => nowValue,
  })

  const first = tracker.recordFailure('crashed')
  assert.equal(first.action, 'reload')
  assert.equal(first.attempts, 1)

  nowValue += 15_000
  const second = tracker.recordFailure('crashed')
  assert.equal(second.action, 'dialog')
  assert.equal(second.attempts, 2)

  // Após expirar a janela de 60 s, volta a permitir 1 reload automático
  nowValue += 65_000
  const third = tracker.recordFailure('oom')
  assert.equal(third.action, 'reload')
  assert.equal(third.attempts, 1)

  // reset limpa histórico imediatamente
  tracker.reset()
  const afterReset = tracker.recordFailure('crashed')
  assert.equal(afterReset.action, 'reload')
  assert.equal(afterReset.attempts, 1)
})

test('decideCrashAction respeita maxAutoReloads', () => {
  assert.equal(decideCrashAction(1, 1), 'reload')
  assert.equal(decideCrashAction(2, 1), 'dialog')
  assert.equal(decideCrashAction(1, 0), 'dialog')
})

test('isIgnorableLoadError ignora ERR_ABORTED (-3) e origens externas, mas nao falha de mainFrame local', () => {
  assert.equal(isIgnorableLoadError(-3, 'http://127.0.0.1:49200/', 'http://127.0.0.1:49200'), true)
  assert.equal(isIgnorableLoadError(-102, 'http://127.0.0.1:49200/chats/conv_1', 'http://127.0.0.1:49200'), false)
  assert.equal(isIgnorableLoadError(-105, 'https://external.example/embed', 'http://127.0.0.1:49200'), true)
  assert.equal(isIgnorableLoadError(-102, 'http://127.0.0.1:49200/', null), false)
})

test('sanitizeDeepLinkTarget aceita IDs validos e rejeita path traversal e caracteres invalidos', () => {
  assert.deepEqual(
    sanitizeDeepLinkTarget({ conversationId: 'conv_a1b2c3d4e5f6', projectId: null }),
    { conversationId: 'conv_a1b2c3d4e5f6', projectId: null },
  )
  assert.deepEqual(
    sanitizeDeepLinkTarget({ conversationId: 'conv-01_ab', projectId: 'proj_99-zz' }),
    { conversationId: 'conv-01_ab', projectId: 'proj_99-zz' },
  )
  assert.deepEqual(
    sanitizeDeepLinkTarget({ conversationId: 'conv_123' }),
    { conversationId: 'conv_123', projectId: null },
  )

  // Rejeições de segurança
  assert.equal(sanitizeDeepLinkTarget(null), null)
  assert.equal(sanitizeDeepLinkTarget({ conversationId: '' }), null)
  assert.equal(sanitizeDeepLinkTarget({ conversationId: '../secret' }), null)
  assert.equal(sanitizeDeepLinkTarget({ conversationId: 'conv:123' }), null)
  assert.equal(sanitizeDeepLinkTarget({ conversationId: 'conv.123' }), null)
  assert.equal(sanitizeDeepLinkTarget({ conversationId: 'conv 123' }), null)
  assert.equal(sanitizeDeepLinkTarget({ conversationId: 'a'.repeat(129) }), null)
  assert.equal(sanitizeDeepLinkTarget({ conversationId: 'conv_1', projectId: '../evil' }), null)
  assert.equal(sanitizeDeepLinkTarget({ conversationId: 'conv_1', projectId: 'https://evil.example' }), null)
})

test('isValidNotificationTag aceita tags de conversa e rejeita controle/vazio/muito longo', () => {
  assert.equal(isValidNotificationTag('orin:conv:conv_123'), true)
  assert.equal(isValidNotificationTag(''), false)
  assert.equal(isValidNotificationTag('a'.repeat(129)), false)
  assert.equal(isValidNotificationTag('orin:conv:abc\ndef'), false)
  assert.equal(isValidNotificationTag('orin\x00tag'), false)
})

test('shouldRecoverChildProcessGone recupera apenas quedas anormais do processo GPU', () => {
  assert.equal(shouldRecoverChildProcessGone({ type: 'GPU', reason: 'crashed' }), true)
  assert.equal(shouldRecoverChildProcessGone({ type: 'GPU', reason: 'oom' }), true)
  assert.equal(shouldRecoverChildProcessGone({ type: 'GPU', reason: 'killed' }), true)
  assert.equal(shouldRecoverChildProcessGone({ type: 'GPU', reason: 'clean-exit' }), false)
  assert.equal(shouldRecoverChildProcessGone({ type: 'GPU', reason: '' }), false)
  assert.equal(shouldRecoverChildProcessGone({ type: 'Utility', reason: 'crashed' }), false)
  assert.equal(shouldRecoverChildProcessGone(null), false)
})
