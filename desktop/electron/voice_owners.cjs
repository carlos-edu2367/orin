'use strict'

function normalizeVoiceOwner(ownerId) {
  return typeof ownerId === 'string' && ownerId.trim() ? ownerId.trim() : 'default'
}

function createVoiceOwnerTracker() {
  const owners = new Set()

  function setActive(active, ownerId) {
    const key = normalizeVoiceOwner(ownerId)
    if (Boolean(active)) {
      owners.add(key)
    } else {
      owners.delete(key)
    }
    return {
      activeCount: owners.size,
      shouldThrottleBackground: owners.size === 0,
    }
  }

  return {
    setActive,
    activeCount: () => owners.size,
    shouldThrottleBackground: () => owners.size === 0,
  }
}

module.exports = {
  createVoiceOwnerTracker,
  normalizeVoiceOwner,
}
