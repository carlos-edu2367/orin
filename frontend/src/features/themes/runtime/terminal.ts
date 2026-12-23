import { useSyncExternalStore } from 'react'
import type { CompiledTerminal } from '../engine'

let activeTerminal: CompiledTerminal | null = null
const listeners = new Set<() => void>()

/** Called by `runtime/dom.ts` together with the theme sheet. `null` means the built-in terminal colors. */
export function setActiveThemeTerminal(next: CompiledTerminal | null): void {
  if (activeTerminal === next) return
  activeTerminal = next
  listeners.forEach((listener) => listener())
}

export function getActiveThemeTerminal(): CompiledTerminal | null {
  return activeTerminal
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** Terminal colors of the custom theme on screen, or `null` when there is none. */
export function useActiveThemeTerminal(): CompiledTerminal | null {
  return useSyncExternalStore(subscribe, getActiveThemeTerminal, getActiveThemeTerminal)
}
