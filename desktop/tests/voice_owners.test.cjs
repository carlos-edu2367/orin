'use strict'

const test = require('node:test')
const assert = require('node:assert/strict')
const { createVoiceOwnerTracker, normalizeVoiceOwner } = require('../electron/voice_owners.cjs')

test('normalizeVoiceOwner normalizes blank/non-string owner ids to default', () => {
  assert.equal(normalizeVoiceOwner('  live-voice  '), 'live-voice')
  assert.equal(normalizeVoiceOwner(''), 'default')
  assert.equal(normalizeVoiceOwner('   '), 'default')
  assert.equal(normalizeVoiceOwner(null), 'default')
  assert.equal(normalizeVoiceOwner(undefined), 'default')
})

test('createVoiceOwnerTracker keeps background throttling disabled until the last owner releases', () => {
  const tracker = createVoiceOwnerTracker()
  assert.equal(tracker.activeCount(), 0)
  assert.equal(tracker.shouldThrottleBackground(), true)

  // Wake-word acquires
  let state = tracker.setActive(true, 'global-wake-word')
  assert.deepEqual(state, { activeCount: 1, shouldThrottleBackground: false })

  // Duplicate acquire is idempotent
  state = tracker.setActive(true, 'global-wake-word')
  assert.deepEqual(state, { activeCount: 1, shouldThrottleBackground: false })

  // Unrelated chat release does not drop wake-word
  state = tracker.setActive(false, 'chat-voice:c1')
  assert.deepEqual(state, { activeCount: 1, shouldThrottleBackground: false })

  // Live voice acquires concurrently
  state = tracker.setActive(true, 'live-voice')
  assert.deepEqual(state, { activeCount: 2, shouldThrottleBackground: false })

  // Releasing wake-word while live-voice holds keeps throttling OFF
  state = tracker.setActive(false, 'global-wake-word')
  assert.deepEqual(state, { activeCount: 1, shouldThrottleBackground: false })

  // Releasing live-voice (last owner) re-enables background throttling
  state = tracker.setActive(false, 'live-voice')
  assert.deepEqual(state, { activeCount: 0, shouldThrottleBackground: true })
})
