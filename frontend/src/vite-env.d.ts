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
}

interface Window {
  orinDesktop?: OrinDesktopBridge
}
