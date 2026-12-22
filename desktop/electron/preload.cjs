const { contextBridge, ipcRenderer } = require('electron')

contextBridge.exposeInMainWorld('orinDesktop', Object.freeze({
  isDesktop: true,
  startupStatus: () => ipcRenderer.invoke('desktop:startup-status'),
  loadApp: (url) => ipcRenderer.invoke('desktop:load-app', url),
  openLogs: () => ipcRenderer.invoke('desktop:open-logs'),
  exportDiagnostics: () => ipcRenderer.invoke('desktop:export-diagnostics'),
  retry: () => ipcRenderer.invoke('desktop:retry'),
  close: () => ipcRenderer.invoke('desktop:close'),
  onUpdateAvailable: (callback) => {
    const listener = (_event, update) => callback(update)
    ipcRenderer.on('desktop:update-available', listener)
    return () => ipcRenderer.removeListener('desktop:update-available', listener)
  },
  getPreferences: () => ipcRenderer.invoke('desktop:get-preferences'),
  setPreferences: (preferences) => ipcRenderer.invoke('desktop:set-preferences', preferences),
  applyUpdate: () => ipcRenderer.invoke('desktop:apply-update'),
  applyRollback: (options) => ipcRenderer.invoke('desktop:apply-rollback', options || {}),
  notifyCodeMode: (notification) => ipcRenderer.invoke('desktop:notify-code-mode', notification),
  onOpenConversation: (callback) => {
    const listener = (_event, target) => callback(target)
    ipcRenderer.on('desktop:open-conversation', listener)
    return () => ipcRenderer.removeListener('desktop:open-conversation', listener)
  },
  wakeToLiveFriend: () => ipcRenderer.invoke('desktop:wake-live-voice'),
  writeClipboard: (text) => ipcRenderer.invoke('desktop:clipboard-write', typeof text === 'string' ? text : String(text ?? '')),
  setVoiceActive: (active, ownerId) => ipcRenderer.invoke('desktop:set-voice-active', Boolean(active), typeof ownerId === 'string' ? ownerId : undefined),
  onToggleLiveVoice: (callback) => {
    const listener = () => callback()
    ipcRenderer.on('desktop:toggle-live-voice', listener)
    return () => ipcRenderer.removeListener('desktop:toggle-live-voice', listener)
  },
  openOrinPcWindow: () => ipcRenderer.invoke('desktop:open-orin-pc-window'),
  setPcKeyboardCapture: (active) => ipcRenderer.invoke('desktop:set-pc-keyboard-capture', Boolean(active)),
  setWindowTheme: (theme) => ipcRenderer.invoke('desktop:set-window-theme', theme),
}))
