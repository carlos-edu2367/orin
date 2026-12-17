/**
 * Shared owner-tracked voice keep-awake coordinator (B-12 / R-47 / DT-03).
 *
 * Multiple UI sources (global wake-word listener, live voice stage, chat voice hooks)
 * independently hold keep-awake leases so opening or closing a chat never re-enables
 * Electron backgroundThrottling while another owner still needs voice active.
 */

const activeVoiceOwners = new Set<string>()

type VoiceDesktopBridge = {
  setVoiceActive?: (active: boolean, sourceId?: string) => unknown
}

function getDesktopBridge(): VoiceDesktopBridge | undefined {
  if (typeof window === 'undefined') return undefined
  return (window as { orinDesktop?: VoiceDesktopBridge }).orinDesktop
}

export function setVoiceKeepAwake(ownerId: string, active: boolean): boolean {
  const key = ownerId.trim() || 'default'
  const wasActive = activeVoiceOwners.size > 0
  if (active) {
    activeVoiceOwners.add(key)
  } else {
    activeVoiceOwners.delete(key)
  }
  const isNowActive = activeVoiceOwners.size > 0
  const bridge = getDesktopBridge()
  if (bridge && typeof bridge.setVoiceActive === 'function') {
    if (isNowActive) {
      if (!wasActive || active) {
        void bridge.setVoiceActive(true, key)
      }
    } else {
      // Only turn off throttling exemption when NO owners remain active.
      void bridge.setVoiceActive(false, key)
    }
  }
  return isNowActive
}

export function getActiveVoiceOwners(): readonly string[] {
  return Array.from(activeVoiceOwners)
}

export function isAnyVoiceOwnerActive(): boolean {
  return activeVoiceOwners.size > 0
}

export function resetVoiceKeepAwakeForTests(): void {
  activeVoiceOwners.clear()
}
