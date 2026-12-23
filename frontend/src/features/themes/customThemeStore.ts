import { useSyncExternalStore } from 'react'
import type { ThemeAccent, ThemeGlassIntensity } from '../../app/ThemeContext'

export type CustomThemeVariant = 'dark' | 'light'

export interface InactiveCustomThemeState {
  readonly active: false
}

export interface ActiveCustomThemeState {
  readonly active: true
  readonly variant: CustomThemeVariant
  readonly accent: ThemeAccent
  readonly glass: ThemeGlassIntensity
}

export type CustomThemeState = InactiveCustomThemeState | ActiveCustomThemeState

export type CustomThemeStateInput =
  | ActiveCustomThemeState
  | InactiveCustomThemeState
  | null

const INACTIVE_STATE: InactiveCustomThemeState = Object.freeze({ active: false })

let currentState: CustomThemeState = INACTIVE_STATE
const listeners = new Set<() => void>()

function isSameState(a: CustomThemeState, b: CustomThemeState): boolean {
  if (a.active !== b.active) return false
  if (!a.active && !b.active) return true
  return (
    a.active &&
    b.active &&
    a.variant === b.variant &&
    a.accent === b.accent &&
    a.glass === b.glass
  )
}

function normalizeState(next: CustomThemeStateInput): CustomThemeState {
  if (!next || !next.active) {
    return INACTIVE_STATE
  }
  return Object.freeze({
    active: true as const,
    variant: next.variant === 'light' ? 'light' : 'dark',
    accent: next.accent,
    glass: next.glass,
  })
}

export function getCustomThemeState(): CustomThemeState {
  return currentState
}

export function setCustomThemeState(next: CustomThemeStateInput): void {
  const normalized = normalizeState(next)
  if (isSameState(currentState, normalized)) {
    return
  }
  currentState = normalized
  for (const listener of listeners) {
    listener()
  }
}

export function resetCustomThemeState(): void {
  setCustomThemeState(INACTIVE_STATE)
}

export function subscribeCustomThemeState(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

export function useCustomThemeState(): CustomThemeState {
  return useSyncExternalStore(
    subscribeCustomThemeState,
    getCustomThemeState,
    getCustomThemeState,
  )
}
