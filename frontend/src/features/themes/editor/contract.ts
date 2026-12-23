import type { ThemeAssetInfo, ThemeAssets, ThemeDocument, ThemeScope, ThemeVariantName } from '../engine/types'

/** Tabs of the theme editor panel. */
export const THEME_EDITOR_TABS = ['colors', 'parts', 'images', 'fonts', 'layout', 'css'] as const
export type ThemeEditorTab = (typeof THEME_EDITOR_TABS)[number]

/** The tab and, optionally, the part or image slot the panel must show. */
export interface ThemeEditorTarget {
  readonly tab: ThemeEditorTab
  readonly part?: string
  readonly image?: string
}

/** `saving`: a write is queued or in flight. `conflict`: someone else changed the draft or the published theme. */
export type ThemeDraftStatus = 'loading' | 'ready' | 'saving' | 'conflict' | 'error'

export interface ThemeDraftSnapshot {
  readonly themeId: string
  readonly status: ThemeDraftStatus
  /** The document being edited, already showing changes not yet confirmed by the server. */
  readonly theme: ThemeDocument | null
  readonly css: string
  readonly assets: ThemeAssets
  /** There are changes the person has not published. */
  readonly dirty: boolean
  readonly canUndo: boolean
  readonly canRedo: boolean
  readonly errorCode: string | null
}

/**
 * Client of the draft routes (`/v1/themes/{id}/draft`), shared by the editor panel (3C) and by inspection and images
 * (3D). There is one instance per open editor. Changes are visible only in this window until `publish()`.
 */
export interface ThemeDraftStore {
  readonly subscribe: (listener: () => void) => () => void
  readonly getSnapshot: () => ThemeDraftSnapshot
  /**
   * Applies an immutable change. Calls sharing the same `group` in sequence (dragging a slider) become one undo step.
   */
  update(change: (theme: ThemeDocument) => ThemeDocument, options?: { group?: string }): void
  /** Updates the free CSS text in the draft, participating in the same undo/redo history. */
  updateCss(css: string): void
  undo(): void
  redo(): void
  /** Uploads an image or a font into the theme; it only appears after `update` cites `asset:<sha256>`. */
  uploadAsset(file: File): Promise<{ sha256: string; info: ThemeAssetInfo }>
  /** Sends pending changes now, instead of waiting for the automatic save. */
  flush(): Promise<void>
  /** Publishes the draft: the other windows receive the change. */
  publish(): Promise<void>
  /** Throws the draft away and goes back to the published theme. */
  discard(): Promise<void>
  dispose(): void
}

/** What this window shows instead of the published theme while a draft is open. Never written to any cache. */
export interface ThemePreview {
  readonly themeId: string
  readonly theme: ThemeDocument
  readonly assets: ThemeAssets
  /** Forces a variant while editing it; without it, the person's light/dark preference applies. */
  readonly variant?: ThemeVariantName
  /** Scopes that show the preview. Default: every scope. */
  readonly scopes?: readonly ThemeScope[]
}

export interface ThemeEditorOpenState {
  readonly themeId: string
  readonly target: ThemeEditorTarget
}

let openState: ThemeEditorOpenState | null = null
let openerElement: HTMLElement | null = null
const listeners = new Set<() => void>()
const themeListListeners = new Set<() => void>()

function setOpenState(next: ThemeEditorOpenState | null): void {
  if (openState === next) return
  openState = next
  listeners.forEach((listener) => listener())
}

/** Opens the editor panel for one of the person's themes. The panel stays open while navigating. */
export function openThemeEditor(themeId: string, target: ThemeEditorTarget = { tab: 'colors' }): void {
  if (openState === null && typeof document !== 'undefined' && document.activeElement instanceof HTMLElement) {
    openerElement = document.activeElement
  }
  setOpenState({ themeId, target })
}

/** Shows a tab, part or image in the editor that is already open (used by "select in the app"). */
export function focusThemeEditor(target: ThemeEditorTarget): void {
  if (openState) setOpenState({ ...openState, target })
}

export function closeThemeEditor(): void {
  setOpenState(null)
}

/** Returns the element that had focus right before the editor opened, then clears the reference. */
export function consumeThemeEditorOpener(): HTMLElement | null {
  const el = openerElement
  openerElement = null
  return el
}

/** Notifies galleries and listeners that themes or drafts changed (published, discarded, renamed). */
export function notifyThemeListChanged(): void {
  themeListListeners.forEach((listener) => listener())
}

export function subscribeThemeListChanged(listener: () => void): () => void {
  themeListListeners.add(listener)
  return () => {
    themeListListeners.delete(listener)
  }
}

export const themeEditorOpenStore = {
  subscribe(listener: () => void): () => void {
    listeners.add(listener)
    return () => listeners.delete(listener)
  },
  getSnapshot: (): ThemeEditorOpenState | null => openState,
}
