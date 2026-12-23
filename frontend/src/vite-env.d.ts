/// <reference types="vite/client" />

declare module '*.css'

interface OrinDesktopBridge {
  onUpdateAvailable: (callback: (update: { currentVersion: string; latestVersion: string }) => void) => () => void
  /** Activates the downloaded update and reopens Orin on the new version. */
  applyUpdate?: () => Promise<boolean>
  /** Runs out-of-process rollback (`orin update --rollback`) and reopens Orin. */
  applyRollback?: (options?: { restoreDb?: boolean }) => Promise<boolean>
  /** Opens the launcher logs folder in the OS file explorer. */
  openLogs?: () => Promise<string>
  /** Exports redacted diagnostics bundle via local CLI even if backend is stopped. */
  exportDiagnostics?: () => Promise<{ ok: boolean; path?: string; error?: string }>
  /** What closing the window does: ask, keep running in the tray, or quit. */
  getPreferences?: () => Promise<{ closeBehavior: 'ask' | 'background' | 'quit' } | null>
  setPreferences?: (preferences: { closeBehavior: 'ask' | 'background' | 'quit' }) => Promise<{ closeBehavior: 'ask' | 'background' | 'quit' } | null>
  notifyCodeMode?: (notification: {
    title: string
    body: string
    silent?: boolean
    tag?: string
    conversationId?: string
    projectId?: string | null
  }) => Promise<boolean>
  onOpenConversation?: (callback: (target: { conversationId: string; projectId?: string | null }) => void) => () => void
  wakeToLiveFriend?: () => Promise<boolean>
  writeClipboard?: (text: string) => Promise<boolean>
  setVoiceActive?: (active: boolean) => Promise<boolean>
  onToggleLiveVoice?: (callback: () => void) => () => void
  /** Opens or focuses the standalone Orin PC screen window (`/orin-pc/screen`). */
  openOrinPcWindow?: () => Promise<boolean>
  /** Notifies Electron when an Orin PC screen surface captures/releases keyboard focus. */
  setPcKeyboardCapture?: (active: boolean) => Promise<boolean>
  /** Updates the native window background and title bar symbol colors, or resets to defaults with null. */
  setWindowTheme?: (theme: { background: string; symbol: string } | null) => Promise<boolean>
}

interface Window {
  orinDesktop?: OrinDesktopBridge
}

declare module '@novnc/novnc' {
  export interface NoVncRfbOptions {
    shared?: boolean
    credentials?: Record<string, string>
    repeaterID?: string
    wsProtocols?: string[]
  }

  export interface NoVncRfbInstance extends EventTarget {
    scaleViewport: boolean
    resizeSession: boolean
    focusOnClick: boolean
    clipViewport: boolean
    dragViewport: boolean
    viewOnly: boolean
    disconnect(): void
    focus(options?: { preventScroll?: boolean }): void
    blur(): void
  }

  export default class RFB extends EventTarget implements NoVncRfbInstance {
    constructor(target: HTMLElement, urlOrChannel: string | WebSocket, options?: NoVncRfbOptions)
    scaleViewport: boolean
    resizeSession: boolean
    focusOnClick: boolean
    clipViewport: boolean
    dragViewport: boolean
    viewOnly: boolean
    disconnect(): void
    focus(options?: { preventScroll?: boolean }): void
    blur(): void
  }
}
