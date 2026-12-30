const { app, BrowserWindow, clipboard, dialog, globalShortcut, ipcMain, Menu, nativeImage, Notification, powerMonitor, session, shell, Tray } = require('electron')
const { execFile, spawn } = require('node:child_process')
const fs = require('node:fs/promises')
const os = require('node:os')
const path = require('node:path')
const { pathToFileURL } = require('node:url')
const {
  createRecoveryTracker,
  isIgnorableLoadError,
  isValidNotificationTag,
  sanitizeDeepLinkTarget,
  shouldRecoverChildProcessGone,
} = require('./recovery.cjs')
const {
  UPDATE_CHECK_INTERVAL_MS,
  UPDATE_TICK_INTERVAL_MS,
  isNewerVersion,
  repositoryReleaseUrl,
  rollbackCommandArgs,
  safeCodeModeNotification,
  shouldCheckForUpdate,
  updateRelease,
  updateReleaseFromStatus,
} = require('./update_helpers.cjs')
const { createVoiceOwnerTracker } = require('./voice_owners.cjs')
const { configureWindowsGpuSwitches } = require('./gpu_flags.cjs')
const { buildOrinPcWindowOptions, createOrinPcWindowController } = require('./orin_pc_window.cjs')
const {
  applyWindowTheme,
  buildTitleBarOverlay,
  clonePreferences,
  isMainWindowMainFrame,
  mergeCloseBehaviorPreference,
  parseWindowThemePayload,
  resolveWindowTheme,
  sanitizeStoredPreferences,
  withWindowThemePreference,
} = require('./window_theme.cjs')
const {
  LIVE_VOICE_ACCELERATOR,
  createPcKeyboardCaptureController,
} = require('./pc_keyboard_capture.cjs')
const {
  argumentValueFrom,
  buildReadySnapshot,
  discoverRunningServer,
  ensureStatusServices,
  findBundledLauncherCommand,
  isLoopbackOrinUrl,
  isSplashFrameUrl,
  normalizeOrigin,
  probeOrinServer,
  readJsonFile,
  resolveStatusFilePath,
  shouldLifecycleActOnStatus,
  shouldProbeExistingServer,
} = require('./startup_probe.cjs')

const splashHtmlPath = path.join(__dirname, 'splash.html')
const initialStatusTarget = resolveStatusFilePath(argumentValue('--status-file'), {
  appDir: __dirname,
  isPackaged: Boolean(app && app.isPackaged),
})
let statusFile = initialStatusTarget.path
let statusRunDir = initialStatusTarget.runDir
let hasExplicitStatusFile = initialStatusTarget.explicit
const processStartedAtMs = Date.now()
const devtools = process.argv.includes('--devtools')
// Started at sign-in: no window, only the tray icon. The launcher keeps running either way.
const startHidden = process.argv.includes('--background')
const iconPath = path.join(__dirname, 'assets', 'orin-logo.png')
let mainWindow = null
let appUrl = null
let attachedToExistingServer = false
let baselineStatusUpdatedAt = null
let lastLoadAppFailedAt = 0
let bootstrappedLauncher = false
let lastStartupStatus = null
const pcKeyboardCapture = createPcKeyboardCaptureController({
  globalShortcut,
  shortcuts: [
    {
      accelerator: LIVE_VOICE_ACCELERATOR,
      handler: () => {
        wakeWindowToForeground()
        if (mainWindow && !mainWindow.isDestroyed()) {
          mainWindow.webContents.send('desktop:toggle-live-voice')
        }
      },
    },
  ],
})
const orinPcWindow = createOrinPcWindowController({
  createWindow: () => {
    const win = new BrowserWindow(
      buildOrinPcWindowOptions({
        preloadPath: path.join(__dirname, 'preload.cjs'),
        iconPath,
        backgroundColor: resolveWindowTheme(preferences.windowTheme).background,
      }),
    )
    const senderId = win.webContents && typeof win.webContents.id === 'number'
      ? win.webContents.id
      : 'orin-pc-window'
    if (typeof win.on === 'function') {
      win.on('blur', () => {
        pcKeyboardCapture.releaseWindow(senderId)
      })
      win.on('closed', () => {
        pcKeyboardCapture.releaseWindow(senderId)
      })
    }
    return win
  },
  protectNavigation: (win) => protectNavigation(win),
  getAppUrl: () => appUrl,
})
let closing = false
let retrying = false
let updating = false
let lifecycleTimer = null
let updateScheduleTimer = null
let lastUpdateCheckAt = null
let powerResumeHandler = null
let postLoadStarted = false
let tray = null
let asking = false
let announcedBackground = false
const activeNotificationsByTag = new Map()
const recovery = createRecoveryTracker({ maxAutoReloads: 1, windowMs: 60_000 })
const gpuRecovery = createRecoveryTracker({ maxAutoReloads: 2, windowMs: 60_000 })
let unresponsiveTimer = null
let reloadTimer = null
let recoveryDialogOpen = false
let windowUnresponsive = false

let preferences = { closeBehavior: 'ask' }

if (process.platform === 'win32' && typeof app.setAppUserModelId === 'function') {
  app.setAppUserModelId('dev.orin.desktop')
}

const hasSingleInstanceLock = app.requestSingleInstanceLock()
if (!hasSingleInstanceLock) {
  app.quit()
}

try {
  configureWindowsGpuSwitches(app.commandLine)
} catch {
  // Ignore in test environments where commandLine may not be stubbed.
}
try {
  app.commandLine.appendSwitch('autoplay-policy', 'no-user-gesture-required')
} catch {
  // Ignore in test environments where commandLine may not be stubbed.
}

app.on('second-instance', (_event, commandLine) => {
  showWindow()
  void recoverFromSplashOnWake(commandLine).catch((err) => {
    console.error('[orin-desktop] second-instance recovery failed:', err)
  })
})

app.on('child-process-gone', (_event, details) => {
  if (closing || !shouldRecoverChildProcessGone(details)) return
  if (!mainWindow || mainWindow.isDestroyed()) return
  const reason = (details && details.reason) || 'gpu-process-gone'
  console.warn('[orin-desktop] GPU process gone:', reason, details && details.exitCode)
  const outcome = gpuRecovery.recordFailure(`gpu:${reason}`)
  if (outcome.action === 'reload') {
    clearReloadTimer()
    reloadTimer = setTimeout(() => {
      reloadTimer = null
      reloadAppView()
    }, 400)
    return
  }
  clearReloadTimer()
  void showRecoveryDialog(
    'O processo gráfico do Orin foi interrompido repetidamente',
    `Motivo: ${outcome.reason}. Você pode reiniciar a interface (suas conversas continuam ativas) ou abrir os logs para diagnóstico.`,
  )
})

app.whenReady().then(async () => {
  if (!hasSingleInstanceLock) {
    return
  }
  if (process.argv.includes('--focus-only')) {
    app.quit()
    return
  }
  // Orin owns its navigation through the application UI. The stock Electron
  // File/Edit/View bar is both redundant and visually disconnected from it.
  Menu.setApplicationMenu(null)
  if (session && session.defaultSession) {
    const allowedPermissions = new Set([
      'media',
      'microphone',
      'audioCapture',
      'clipboard-sanitized-write',
      'clipboard-read',
    ])
    session.defaultSession.setPermissionCheckHandler((webContents, permission, requestingOrigin) => {
      if (allowedPermissions.has(permission) && isLocalOrinUrl(requestingOrigin || (webContents && webContents.getURL()))) {
        return true
      }
      return false
    })
    session.defaultSession.setPermissionRequestHandler((webContents, permission, callback, details) => {
      const origin = (details && details.requestingUrl) || (webContents && webContents.getURL()) || ''
      if (allowedPermissions.has(permission) && isLocalOrinUrl(origin)) {
        callback(true)
        return
      }
      callback(false)
    })
  }
  pcKeyboardCapture.enable()
  preferences = await loadPreferences()
  registerIpc()
  const initialWindowTheme = resolveWindowTheme(preferences.windowTheme)
  mainWindow = new BrowserWindow({
    width: 1120,
    height: 760,
    minWidth: 900,
    minHeight: 620,
    show: false,
    backgroundColor: initialWindowTheme.background,
    title: 'Orin',
    icon: iconPath,
    autoHideMenuBar: true,
    titleBarStyle: 'hidden',
    titleBarOverlay: buildTitleBarOverlay(initialWindowTheme),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      backgroundThrottling: true,
    },
  })
  protectNavigation(mainWindow)
  attachRecoveryHandlers(mainWindow)
  attachVisualReloadShortcuts(mainWindow)
  const mainWindowSenderId = mainWindow.webContents && typeof mainWindow.webContents.id === 'number'
    ? mainWindow.webContents.id
    : 'main-window'
  mainWindow.on('focus', () => {
    if (mainWindow && !mainWindow.isDestroyed() && typeof mainWindow.flashFrame === 'function') {
      mainWindow.flashFrame(false)
    }
  })
  mainWindow.on('blur', () => {
    pcKeyboardCapture.releaseWindow(mainWindowSenderId)
  })
  mainWindow.on('closed', () => {
    pcKeyboardCapture.releaseWindow(mainWindowSenderId)
  })
  mainWindow.on('close', (event) => {
    if (closing) return
    event.preventDefault()
    void handleCloseRequest().catch((err) => {
      console.error('[orin-desktop] close handler failed:', err)
    })
  })
  await mainWindow.loadFile(path.join(__dirname, 'splash.html'))
  if (startHidden) createTray()
  else mainWindow.show()
  if (devtools) mainWindow.webContents.openDevTools({ mode: 'detach' })
}).catch((err) => {
  console.error('[orin-desktop] startup failed:', err)
})

app.on('window-all-closed', () => app.quit())

app.on('will-quit', () => {
  pcKeyboardCapture.disable()
  try {
    if (globalShortcut && typeof globalShortcut.unregisterAll === 'function') {
      globalShortcut.unregisterAll()
    }
  } catch {
    // Ignore shortcut cleanup failures during quit.
  }
})

function registerIpc() {
  ipcMain.handle('desktop:startup-status', async (event) => {
    if (!fromSplash(event)) return null
    const status = await resolveStartupStatus()
    // A hidden start must not hide a failure: nobody would ever learn why Orin is not running.
    if (status && status.mode === 'error' && startHidden) showWindow()
    return status
  })
  ipcMain.handle('desktop:get-preferences', (event) => fromApp(event) ? clonePreferences(preferences) : null)
  ipcMain.handle('desktop:set-preferences', async (event, value) => {
    if (!fromApp(event)) return null
    const { changed, next } = mergeCloseBehaviorPreference(preferences, value)
    if (changed) await savePreferences(next)
    return clonePreferences(preferences)
  })
  ipcMain.handle('desktop:set-window-theme', async (event, payload) => {
    if (!isMainWindowMainFrame(event, mainWindow, fromApp)) return false
    const parsed = parseWindowThemePayload(payload)
    if (!parsed.valid) return false
    applyWindowTheme(mainWindow, parsed.theme, { includeTitleBarOverlay: true })
    applyWindowTheme(orinPcWindow.getWindow(), parsed.theme, { includeTitleBarOverlay: false })
    const { changed, next } = withWindowThemePreference(preferences, parsed.theme)
    if (changed) {
      await savePreferences(next)
    }
    return true
  })
  ipcMain.handle('desktop:load-app', async (event, url) => {
    if (!fromSplash(event)) return false
    return loadAppUrl(url)
  })
  ipcMain.handle('desktop:open-logs', async (event) => {
    if (!fromSplash(event) && !fromApp(event)) return ''
    return openLogsDirectory()
  })
  ipcMain.handle('desktop:export-diagnostics', async (event) => {
    if (!fromSplash(event) && !fromApp(event)) return { ok: false, error: 'origem não autorizada' }
    return exportDiagnostics()
  })
  ipcMain.handle('desktop:retry', (event) => fromSplash(event) ? retryStartup() : false)
  ipcMain.handle('desktop:apply-update', (event) => fromApp(event) ? applyUpdate() : false)
  ipcMain.handle('desktop:apply-rollback', (event, options) => fromApp(event) ? applyRollback(options) : false)
  ipcMain.handle('desktop:close', (event) => {
    if (!fromSplash(event)) return false
    closeWindow()
    return true
  })
  ipcMain.handle('desktop:notify-code-mode', (event, payload) => {
    if (!fromApp(event) || !Notification.isSupported() || !safeCodeModeNotification(payload)) return false
    const tag = typeof payload.tag === 'string' ? payload.tag : null
    if (tag && activeNotificationsByTag.has(tag)) {
      const previous = activeNotificationsByTag.get(tag)
      try {
        previous.close()
      } catch {}
      activeNotificationsByTag.delete(tag)
    }
    const deepLink = payload.conversationId !== undefined
      ? sanitizeDeepLinkTarget({ conversationId: payload.conversationId, projectId: payload.projectId })
      : null
    const notification = new Notification({
      title: payload.title,
      body: payload.body,
      icon: iconPath,
      silent: payload.silent === true,
    })
    if (tag) {
      const clearTag = () => {
        if (activeNotificationsByTag.get(tag) === notification) {
          activeNotificationsByTag.delete(tag)
        }
      }
      activeNotificationsByTag.set(tag, notification)
      notification.on('close', clearTag)
      notification.on('failed', clearTag)
    }
    notification.on('click', () => {
      showWindow()
      if (deepLink && mainWindow && !mainWindow.isDestroyed()) {
        mainWindow.webContents.send('desktop:open-conversation', deepLink)
      }
    })
    notification.show()
    if (mainWindow && !mainWindow.isDestroyed()) {
      const focused = typeof mainWindow.isFocused === 'function' ? mainWindow.isFocused() : false
      if (!focused && typeof mainWindow.flashFrame === 'function') {
        mainWindow.flashFrame(true)
      }
    }
    return true
  })
  ipcMain.handle('desktop:wake-live-voice', (event) => {
    if (!fromApp(event)) return false
    wakeWindowToForeground()
    return true
  })
  ipcMain.handle('desktop:clipboard-write', (event, text) => {
    if (!fromApp(event) && !fromSplash(event)) return false
    if (typeof text !== 'string') return false
    if (!clipboard || typeof clipboard.writeText !== 'function') return false
    try {
      clipboard.writeText(text)
      return true
    } catch {
      return false
    }
  })
  const voiceOwners = createVoiceOwnerTracker()
  ipcMain.handle('desktop:set-voice-active', (event, active, ownerId) => {
    if (!fromApp(event)) return false
    const { shouldThrottleBackground } = voiceOwners.setActive(active, ownerId)
    if (
      mainWindow &&
      !mainWindow.isDestroyed() &&
      mainWindow.webContents &&
      typeof mainWindow.webContents.setBackgroundThrottling === 'function'
    ) {
      mainWindow.webContents.setBackgroundThrottling(shouldThrottleBackground)
    }
    return true
  })
  ipcMain.handle('desktop:open-orin-pc-window', async (event) => {
    if (!fromApp(event)) return false
    try {
      return await orinPcWindow.open()
    } catch (err) {
      console.error('[orin-desktop] open-orin-pc-window failed:', err)
      return false
    }
  })
  ipcMain.handle('desktop:set-pc-keyboard-capture', (event, active) => {
    if (!fromApp(event)) return false
    const senderId = event && event.sender && typeof event.sender.id === 'number'
      ? event.sender.id
      : 'default'
    pcKeyboardCapture.setCaptured(senderId, Boolean(active))
    return true
  })
}

async function openLogsDirectory() {
  const status = await readStatus()
  if (!status || typeof status.logs_dir !== 'string') return ''
  return shell.openPath(status.logs_dir)
}

function startPostLoadServicesOnce() {
  if (postLoadStarted || closing) return
  postLoadStarted = true
  watchLauncherLifecycle()
  startUpdateScheduler()
  void checkForUpdate().catch((err) => {
    console.error('[orin-desktop] checkForUpdate failed:', err)
  })
}

function startUpdateScheduler() {
  if (updateScheduleTimer) return
  updateScheduleTimer = setInterval(() => {
    if (closing || !appUrl) return
    if (shouldCheckForUpdate(lastUpdateCheckAt, Date.now(), UPDATE_CHECK_INTERVAL_MS)) {
      void checkForUpdate().catch((err) => {
        console.error('[orin-desktop] scheduled checkForUpdate failed:', err)
      })
    }
  }, UPDATE_TICK_INTERVAL_MS)
  if (typeof updateScheduleTimer.unref === 'function') {
    updateScheduleTimer.unref()
  }
  if (powerMonitor && typeof powerMonitor.on === 'function' && !powerResumeHandler) {
    powerResumeHandler = () => {
      if (closing || !appUrl) return
      if (shouldCheckForUpdate(lastUpdateCheckAt, Date.now(), UPDATE_CHECK_INTERVAL_MS)) {
        void checkForUpdate().catch((err) => {
          console.error('[orin-desktop] resume checkForUpdate failed:', err)
        })
      }
    }
    powerMonitor.on('resume', powerResumeHandler)
  }
}

function stopUpdateScheduler() {
  if (updateScheduleTimer) {
    clearInterval(updateScheduleTimer)
    updateScheduleTimer = null
  }
  if (powerMonitor && powerResumeHandler && typeof powerMonitor.removeListener === 'function') {
    powerMonitor.removeListener('resume', powerResumeHandler)
    powerResumeHandler = null
  }
}

function clearReloadTimer() {
  if (reloadTimer) {
    clearTimeout(reloadTimer)
    reloadTimer = null
  }
}

function ensureWindowVisibleForDialog() {
  if (!mainWindow || mainWindow.isDestroyed()) return
  const visible = typeof mainWindow.isVisible === 'function' ? mainWindow.isVisible() : true
  const minimized = typeof mainWindow.isMinimized === 'function' ? mainWindow.isMinimized() : false
  if (!visible || minimized) {
    showWindow()
  }
}

/** The page open right now when it belongs to the app, so a reload asked by the person stays in the conversation. */
function currentAppPage() {
  try {
    const open = new URL(mainWindow.webContents.getURL())
    return open.origin === new URL(appUrl).origin ? open.toString() : appUrl
  } catch {
    return appUrl
  }
}

/** Recovery goes back to the start page on purpose: the page that was open may be what broke the window. */
function reloadAppView({ keepPage = false } = {}) {
  if (!mainWindow || mainWindow.isDestroyed()) return
  if (appUrl) {
    void mainWindow.loadURL(keepPage ? currentAppPage() : appUrl)
      .then(() => {
        startPostLoadServicesOnce()
      })
      .catch((err) => {
        console.error('[orin-desktop] reloadAppView loadURL failed:', err)
      })
  } else {
    void mainWindow.loadFile(path.join(__dirname, 'splash.html')).catch((err) => {
      console.error('[orin-desktop] reloadAppView splash loadFile failed:', err)
    })
  }
}

function isVisualReloadShortcut(input) {
  if (!input || input.type !== 'keyDown' || input.isAutoRepeat) return false
  const key = typeof input.key === 'string' ? input.key.toLowerCase() : ''
  if (key === 'f5') {
    return !input.alt && !input.meta
  }
  if (key === 'r') {
    return Boolean((input.control || input.meta) && !input.alt)
  }
  return false
}

function attachVisualReloadShortcuts(window) {
  if (!window || !window.webContents || typeof window.webContents.on !== 'function') return
  window.webContents.on('before-input-event', (event, input) => {
    if (!isVisualReloadShortcut(input)) return
    if (event && typeof event.preventDefault === 'function') {
      event.preventDefault()
    }
    reloadAppView({ keepPage: true })
  })
}

function clearUnresponsiveTimer() {
  if (unresponsiveTimer) {
    clearTimeout(unresponsiveTimer)
    unresponsiveTimer = null
  }
}

async function showRecoveryDialog(title, detail) {
  clearReloadTimer()
  if (closing || recoveryDialogOpen || !mainWindow || mainWindow.isDestroyed()) return
  recoveryDialogOpen = true
  try {
    while (!closing && mainWindow && !mainWindow.isDestroyed()) {
      ensureWindowVisibleForDialog()
      const { response } = await dialog.showMessageBox(mainWindow, {
        type: 'error',
        title,
        message: title,
        detail,
        buttons: ['Reiniciar interface', 'Abrir logs', 'Fechar'],
        defaultId: 0,
        cancelId: 2,
        noLink: true,
        icon: nativeImage.createFromPath(iconPath),
      })
      if (response === 0) {
        recovery.reset()
        gpuRecovery.reset()
        reloadAppView()
        break
      }
      if (response === 1) {
        await openLogsDirectory()
        continue
      }
      if (response === 2) {
        await closeWindow()
        break
      }
      break
    }
  } catch (err) {
    console.error('[orin-desktop] recovery dialog failed:', err)
  } finally {
    recoveryDialogOpen = false
  }
}

function attachRecoveryHandlers(window) {
  window.webContents.on('did-finish-load', () => {
    if (appUrl && isLocalOrinUrl(window.webContents.getURL())) {
      startPostLoadServicesOnce()
    }
  })

  window.webContents.on('render-process-gone', (_event, details) => {
    if (closing || !details || details.reason === 'clean-exit') return
    clearReloadTimer()
    const outcome = recovery.recordFailure(details.reason || 'render-process-gone')
    if (outcome.action === 'reload') {
      reloadAppView()
      return
    }
    void showRecoveryDialog(
      'A interface do Orin foi encerrada inesperadamente',
      `Motivo: ${outcome.reason}. Você pode reiniciar a interface ou abrir os logs para diagnóstico.`,
    )
  })

  window.webContents.on('did-fail-load', (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
    if (closing || !isMainFrame || isIgnorableLoadError(errorCode, validatedURL, appUrl)) return
    const outcome = recovery.recordFailure(`load:${errorCode}`)
    if (outcome.action === 'reload') {
      clearReloadTimer()
      reloadTimer = setTimeout(() => {
        reloadTimer = null
        reloadAppView()
      }, 800)
      return
    }
    clearReloadTimer()
    void showRecoveryDialog(
      'Não foi possível carregar a interface do Orin',
      `Erro ${errorCode}: ${errorDescription || 'falha ao carregar a tela'}. Você pode reiniciar a interface ou abrir os logs.`,
    )
  })

  window.on('unresponsive', () => {
    windowUnresponsive = true
    if (closing || unresponsiveTimer) return
    unresponsiveTimer = setTimeout(async () => {
      unresponsiveTimer = null
      if (closing || !windowUnresponsive || recoveryDialogOpen || !mainWindow || mainWindow.isDestroyed()) return
      recoveryDialogOpen = true
      try {
        while (windowUnresponsive && !closing && mainWindow && !mainWindow.isDestroyed()) {
          ensureWindowVisibleForDialog()
          const { response } = await dialog.showMessageBox(mainWindow, {
            type: 'warning',
            title: 'A interface do Orin não está respondendo',
            message: 'A interface do Orin parou de responder.',
            detail: 'Você pode continuar aguardando, recarregar a interface ou abrir a pasta de logs.',
            buttons: ['Aguardar', 'Recarregar', 'Abrir logs'],
            defaultId: 0,
            cancelId: 0,
            noLink: true,
            icon: nativeImage.createFromPath(iconPath),
          })
          if (response === 1) {
            clearReloadTimer()
            recovery.reset()
            gpuRecovery.reset()
            reloadAppView()
            break
          }
          if (response === 2) {
            await openLogsDirectory()
            continue
          }
          break
        }
      } catch (err) {
        console.error('[orin-desktop] unresponsive dialog failed:', err)
      } finally {
        recoveryDialogOpen = false
      }
    }, 15_000)
  })

  window.on('responsive', () => {
    windowUnresponsive = false
    clearUnresponsiveTimer()
  })

  window.on('closed', () => {
    windowUnresponsive = false
    clearUnresponsiveTimer()
    clearReloadTimer()
    stopLauncherLifecycle()
    stopUpdateScheduler()
  })
}

async function checkForUpdate(options = {}) {
  if (!appUrl) return
  const refresh = Boolean(options && options.refresh)
  const cache = path.join(app.getPath('userData'), 'orin-update.json')
  let prior = null
  if (!refresh) {
    try {
      prior = JSON.parse(await fs.readFile(cache, 'utf8'))
      if (prior && prior.checkedAt && !shouldCheckForUpdate(prior.checkedAt, Date.now(), UPDATE_CHECK_INTERVAL_MS)) {
        lastUpdateCheckAt = Date.parse(prior.checkedAt)
        const cachedRelease = updateRelease(prior.release)
        if (cachedRelease && isNewerVersion(cachedRelease.version, app.getVersion())) showUpdateFlag(cachedRelease)
        return
      }
    } catch {}
  }
  try {
    const endpoint = `${new URL(appUrl).origin}/v1/installation/status${refresh ? '?refresh=true' : ''}`
    const response = await fetch(endpoint, { signal: AbortSignal.timeout(8000) })
    if (!response.ok) return
    const payload = await response.json()
    const release = updateReleaseFromStatus(payload)
    const now = Date.now()
    lastUpdateCheckAt = now
    await fs.writeFile(cache, JSON.stringify({ checkedAt: new Date(now).toISOString(), release }), 'utf8')
    if (!release || !isNewerVersion(release.version, app.getVersion())) return
    showUpdateFlag(release)
  } catch {
    // Updates are advisory. Offline/startup use must never be delayed or fail.
  }
}

function showUpdateFlag(release) {
  if (!mainWindow || mainWindow.isDestroyed()) return
  const currentVersion = app.getVersion()
  const label = `Orin ${release.version} is available. Open Orin to download and install it.`
  mainWindow.setTitle(`Orin - Update ${release.version} available`)
  if (process.platform === 'win32') mainWindow.setOverlayIcon(updateOverlayIcon(), label)
  mainWindow.webContents.send('desktop:update-available', {
    currentVersion,
    latestVersion: release.version,
  })
}

// The app downloads and verifies the release in the background (the API's
// update job); this only performs the last step. `orin update --apply --restart`
// stops this Orin, activates the prepared version (undoing it automatically if
// the new one does not start) and reopens the window. It must outlive us, hence
// detached: this window closes itself when the launcher reports "stopped".
async function applyUpdate() {
  if (updating) return false
  const command = await updateCommand()
  if (!command) return false
  try {
    const child = spawn(command[0], command.slice(1), {
      cwd: path.dirname(command[0]),
      detached: process.platform !== 'win32',
      stdio: 'ignore',
      windowsHide: true,
    })
    child.unref()
    updating = true
    return true
  } catch {
    return false
  }
}

async function updateCommand() {
  const status = await readStatus()
  if (!status || !Array.isArray(status.restart_command) || status.restart_command.length === 0) return null
  if (!status.restart_command.every((part) => typeof part === 'string' && part.length > 0)) return null
  const [executable, ...arguments] = status.restart_command
  try {
    await fs.access(executable)
  } catch {
    return null
  }
  return [executable, ...arguments, 'update', '--apply', '--restart', '--detach']
}

async function applyRollback(options = {}) {
  if (updating) return false
  const command = await rollbackCommand(options)
  if (!command) return false
  try {
    const child = spawn(command[0], command.slice(1), {
      cwd: path.dirname(command[0]),
      detached: process.platform !== 'win32',
      stdio: 'ignore',
      windowsHide: true,
    })
    child.unref()
    updating = true
    return true
  } catch {
    return false
  }
}

async function rollbackCommand(options = {}) {
  const status = await readStatus()
  if (!status || !Array.isArray(status.restart_command) || status.restart_command.length === 0) return null
  if (!status.restart_command.every((part) => typeof part === 'string' && part.length > 0)) return null
  const [executable, ...arguments] = status.restart_command
  try {
    await fs.access(executable)
  } catch {
    return null
  }
  return [executable, ...rollbackCommandArgs(arguments, options)]
}

function updateOverlayIcon() {
  const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"><circle cx="16" cy="16" r="15" fill="#a855f7"/><path d="M16 7v12m0 0-5-5m5 5 5-5M9 24h14" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"/></svg>'
  return nativeImage.createFromDataURL(`data:image/svg+xml;base64,${Buffer.from(svg).toString('base64')}`)
}

async function readStatus() {
  if (!statusFile) return null
  return readJsonFile(statusFile, fs)
}

async function readInstanceState() {
  if (!statusRunDir) return null
  return readJsonFile(path.join(statusRunDir, 'instance.json'), fs)
}

async function loadAppUrl(url) {
  if (!isLoopbackOrinUrl(url)) return false
  if (!mainWindow || mainWindow.isDestroyed()) return false
  clearReloadTimer()
  appUrl = url
  try {
    await mainWindow.loadURL(url)
    lastLoadAppFailedAt = 0
    retrying = false
    startPostLoadServicesOnce()
    return true
  } catch (err) {
    lastLoadAppFailedAt = Date.now()
    console.error('[orin-desktop] initial loadURL failed:', err)
    return false
  }
}

async function resolveStartupStatus(options = {}) {
  const forceProbe = Boolean(options && options.forceProbe)
  const rawStatus = await readStatus()
  const nowMs = Date.now()
  const loadFailedRecently = lastLoadAppFailedAt > 0 && (nowMs - lastLoadAppFailedAt) < 15_000

  if (retrying && rawStatus && (rawStatus.mode === 'error' || rawStatus.mode === 'stopped' || rawStatus.mode === 'ready')) {
    retrying = false
  }

  const probeNeeded = forceProbe || shouldProbeExistingServer({
    status: rawStatus,
    hasExplicitStatusFile,
    bootstrappedLauncher,
    loadFailedRecently,
    nowMs,
    processStartedAtMs,
  })

  if (probeNeeded) {
    const instance = await readInstanceState()
    const discoveredUrl = await discoverRunningServer({
      status: rawStatus,
      instance,
      includeDefaultPort: !hasExplicitStatusFile || !rawStatus || rawStatus.mode !== 'ready' || loadFailedRecently,
    })
    if (discoveredUrl) {
      const matchesExplicitReady = Boolean(
        hasExplicitStatusFile &&
        rawStatus &&
        rawStatus.mode === 'ready' &&
        normalizeOrigin(rawStatus.url) === normalizeOrigin(discoveredUrl),
      )
      attachedToExistingServer = !matchesExplicitReady
      baselineStatusUpdatedAt = rawStatus && typeof rawStatus.updated_at === 'string'
        ? rawStatus.updated_at
        : null
      const readySnapshot = buildReadySnapshot(discoveredUrl, {
        baseStatus: rawStatus,
        runDir: statusRunDir,
        restartCommand: findBundledLauncherCommand({ status: rawStatus }) || [],
        attachedExisting: attachedToExistingServer,
      })
      lastStartupStatus = readySnapshot
      return readySnapshot
    }

    if (!hasExplicitStatusFile && !bootstrappedLauncher) {
      const command = findBundledLauncherCommand({ status: rawStatus })
      if (command) {
        bootstrappedLauncher = true
        try {
          const [executable, ...baseArgs] = command
          const child = spawn(executable, [...baseArgs, '--desktop', '--desktop-reuse'], {
            cwd: path.dirname(executable),
            detached: process.platform !== 'win32',
            stdio: 'ignore',
            windowsHide: true,
          })
          child.unref()
          const startingSnapshot = ensureStatusServices({
            version: 1,
            mode: 'starting',
            message: 'Iniciando o Orin…',
            updated_at: new Date().toISOString(),
            url: null,
            logs_dir: (rawStatus && rawStatus.logs_dir) || path.join(path.dirname(statusRunDir), 'logs'),
            shutdown_file: (rawStatus && rawStatus.shutdown_file) || path.join(statusRunDir, 'stop.request'),
            restart_command: command,
          })
          lastStartupStatus = startingSnapshot
          return startingSnapshot
        } catch {
          bootstrappedLauncher = false
        }
      } else if (!rawStatus || rawStatus.mode === 'stopped') {
        const missingSnapshot = ensureStatusServices({
          version: 1,
          mode: 'error',
          message: 'Nenhum servidor Orin ativo foi encontrado. Inicie pelo atalho do Orin ou tente novamente.',
          updated_at: new Date().toISOString(),
          url: null,
          logs_dir: (rawStatus && rawStatus.logs_dir) || path.join(path.dirname(statusRunDir), 'logs'),
          shutdown_file: (rawStatus && rawStatus.shutdown_file) || path.join(statusRunDir, 'stop.request'),
          restart_command: [],
        })
        lastStartupStatus = missingSnapshot
        return missingSnapshot
      }
    }
  }

  if (rawStatus && rawStatus.mode === 'ready') {
    attachedToExistingServer = false
    baselineStatusUpdatedAt = typeof rawStatus.updated_at === 'string' ? rawStatus.updated_at : null
  }
  const normalized = ensureStatusServices(rawStatus)
  if (normalized) lastStartupStatus = normalized
  return normalized
}

async function recoverFromSplashOnWake(commandLine) {
  if (closing || !mainWindow || mainWindow.isDestroyed()) return false
  const nextStatusFile = argumentValueFrom(commandLine, '--status-file')
  if (nextStatusFile) {
    const target = resolveStatusFilePath(nextStatusFile, {
      appDir: __dirname,
      isPackaged: Boolean(app && app.isPackaged),
    })
    statusFile = target.path
    statusRunDir = target.runDir
    hasExplicitStatusFile = target.explicit
  }
  const currentUrl = typeof mainWindow.webContents.getURL === 'function'
    ? mainWindow.webContents.getURL()
    : ''
  if (appUrl && !isSplashFrameUrl(currentUrl, splashHtmlPath)) {
    return false
  }
  const status = await resolveStartupStatus({ forceProbe: true })
  if (status && status.mode === 'ready' && status.url) {
    return loadAppUrl(status.url)
  }
  return false
}

async function retryStartup() {
  if (retrying) return false
  const status = (await readStatus()) || lastStartupStatus
  const command = findBundledLauncherCommand({ status })
  if (!command) return false
  retrying = true
  try {
    const [executable, ...arguments] = command
    const child = spawn(executable, [...arguments, '--desktop', '--desktop-reuse'], {
      cwd: path.dirname(executable),
      detached: process.platform !== 'win32',
      stdio: 'ignore',
      windowsHide: true,
    })
    child.unref()
    return true
  } catch {
    retrying = false
    return false
  }
}

function protectNavigation(window) {
  window.webContents.setWindowOpenHandler(({ url }) => {
    if (isLocalOrinUrl(url)) {
      window.loadURL(url)
    } else {
      shell.openExternal(url)
    }
    return { action: 'deny' }
  })
  window.webContents.on('will-navigate', (event, url) => {
    if (isLocalOrinUrl(url)) return
    event.preventDefault()
    shell.openExternal(url)
  })
}

function isLocalOrinUrl(value) {
  try {
    const url = new URL(value)
    if (url.protocol !== 'http:' || url.hostname !== '127.0.0.1') return false
    return appUrl === null || url.origin === new URL(appUrl).origin
  } catch {
    return false
  }
}

async function closeWindow() {
  if (closing) return
  closing = true
  clearUnresponsiveTimer()
  clearReloadTimer()
  stopLauncherLifecycle()
  stopUpdateScheduler()
  destroyTray()
  await requestShutdown()
  orinPcWindow.destroyIfOpen()
  if (mainWindow && !mainWindow.isDestroyed()) mainWindow.destroy()
  app.quit()
}

// Closing the window of a running Orin is a real choice: quitting also stops the
// scheduler and the worker, so scheduled work stops with it.
async function handleCloseRequest() {
  // Still starting (or failed): there is nothing to keep alive.
  if (!appUrl || updating) return closeWindow()
  if (preferences.closeBehavior === 'quit') return closeWindow()
  if (preferences.closeBehavior === 'background') return hideToBackground()
  if (asking) return
  asking = true
  try {
    const { response, checkboxChecked } = await dialog.showMessageBox(mainWindow, {
      type: 'question',
      title: 'Fechar o Orin?',
      message: 'Fechar o Orin ou mantê-lo em segundo plano?',
      detail: 'Em segundo plano o Orin continua rodando, sem janela, e suas tarefas agendadas seguem funcionando. Para abri-lo de novo, use o ícone na bandeja do sistema.\n\nVocê pode mudar isso depois em Configurações.',
      buttons: ['Manter em segundo plano', 'Fechar o Orin', 'Cancelar'],
      defaultId: 0,
      cancelId: 2,
      noLink: true,
      checkboxLabel: 'Lembrar minha escolha',
      checkboxChecked: false,
      icon: nativeImage.createFromPath(iconPath),
    })
    if (response === 2) return
    if (checkboxChecked) {
      const { changed, next } = mergeCloseBehaviorPreference(preferences, {
        closeBehavior: response === 0 ? 'background' : 'quit',
      })
      if (changed) await savePreferences(next)
    }
    if (response === 0) hideToBackground()
    else await closeWindow()
  } catch (err) {
    console.error('[orin-desktop] close dialog failed:', err)
  } finally {
    asking = false
  }
}

function hideToBackground() {
  if (!mainWindow || mainWindow.isDestroyed()) return
  if (!createTray()) {
    // No tray on this desktop: minimizing keeps a visible way back.
    mainWindow.minimize()
    return
  }
  mainWindow.hide()
  if (!announcedBackground && Notification.isSupported()) {
    announcedBackground = true
    new Notification({ title: 'O Orin continua em segundo plano', body: 'Suas tarefas agendadas seguem rodando. Use o ícone da bandeja para abrir ou sair.', icon: iconPath, silent: true }).show()
  }
}

function showWindow() {
  if (!mainWindow || mainWindow.isDestroyed()) return
  destroyTray()
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.show()
  mainWindow.focus()
}

function wakeWindowToForeground() {
  if (!mainWindow || mainWindow.isDestroyed()) return
  destroyTray()
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.show()
  try {
    mainWindow.setAlwaysOnTop(true)
    mainWindow.focus()
    mainWindow.setAlwaysOnTop(false)
  } catch {
    mainWindow.focus()
  }
}

function createTray() {
  if (tray) return true
  try {
    const image = nativeImage.createFromPath(iconPath).resize({ width: 18, height: 18 })
    tray = new Tray(image)
    tray.setToolTip('Orin — em segundo plano')
    tray.setContextMenu(Menu.buildFromTemplate([
      { label: 'Abrir o Orin', click: () => showWindow() },
      {
        label: 'Conversa Live (Orin Friend)',
        click: () => {
          wakeWindowToForeground()
          if (mainWindow && !mainWindow.isDestroyed()) {
            mainWindow.webContents.send('desktop:toggle-live-voice')
          }
        },
      },
      {
        label: 'Verificar atualizações',
        click: () => {
          void checkForUpdate({ refresh: true }).catch((err) => {
            console.error('[orin-desktop] manual checkForUpdate failed:', err)
          })
        },
      },
      { type: 'separator' },
      { label: 'Sair do Orin', click: () => closeWindow() },
    ]))
    tray.on('click', () => showWindow())
    return true
  } catch {
    tray = null
    return false
  }
}

function destroyTray() {
  if (!tray) return
  tray.destroy()
  tray = null
}

function preferencesFile() {
  return path.join(app.getPath('userData'), 'orin-preferences.json')
}

async function loadPreferences() {
  try {
    const stored = JSON.parse(await fs.readFile(preferencesFile(), 'utf8'))
    return sanitizeStoredPreferences(stored)
  } catch {}
  return { closeBehavior: 'ask' }
}

let preferencesWriteChain = Promise.resolve()

async function writePreferencesAtomically(filePath, serialized) {
  await fs.mkdir(path.dirname(filePath), { recursive: true })
  const tmpPath = `${filePath}.${process.pid}.${Date.now()}.${Math.random().toString(16).slice(2, 10)}.tmp`
  try {
    await fs.writeFile(tmpPath, serialized, 'utf8')
    await fs.rename(tmpPath, filePath)
  } catch (err) {
    try {
      await fs.unlink(tmpPath)
    } catch {}
    throw err
  }
}

function savePreferences(next) {
  const sanitized = sanitizeStoredPreferences(next)
  preferences = sanitized
  const serialized = JSON.stringify(sanitized)
  const targetPath = preferencesFile()
  const run = preferencesWriteChain.then(async () => {
    try {
      await writePreferencesAtomically(targetPath, serialized)
    } catch {
      // Not persisting only means asking again next time.
    }
  })
  preferencesWriteChain = run.catch(() => {})
  return run
}

function stopLauncherLifecycle() {
  if (lifecycleTimer) {
    clearInterval(lifecycleTimer)
    lifecycleTimer = null
  }
}

async function exportDiagnostics() {
  const status = await readStatus()
  let command = null
  if (status && Array.isArray(status.restart_command) && status.restart_command.length > 0 && status.restart_command.every((p) => typeof p === 'string' && p.length > 0)) {
    command = status.restart_command
  } else if (process.env.ORIN_CLI_EXE) {
    command = [process.env.ORIN_CLI_EXE]
  }
  if (!command) {
    return { ok: false, error: 'Executável do Orin indisponível para gerar o diagnóstico.' }
  }
  const [executable, ...baseArgs] = command
  let targetDir = os.tmpdir()
  try {
    targetDir = app.getPath('downloads') || targetDir
  } catch {}
  const stamp = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19)
  const destPath = path.join(targetDir, `orin-diagnostics-${stamp}.zip`)
  return new Promise((resolve) => {
    execFile(
      executable,
      [...baseArgs, 'doctor', '--output', destPath],
      { timeout: 25_000, windowsHide: true },
      (error) => {
        if (error) {
          resolve({ ok: false, error: 'Falha ao executar `orin doctor` para gerar o diagnóstico.' })
          return
        }
        try {
          shell.showItemInFolder(destPath)
        } catch {}
        resolve({ ok: true, path: destPath })
      },
    )
  })
}

let showedErrorSplash = false

function watchLauncherLifecycle() {
  if (lifecycleTimer) return
  lifecycleTimer = setInterval(async () => {
    try {
      const status = await readStatus()
      if (!status || closing) return
      const action = shouldLifecycleActOnStatus(status, {
        attachedToExistingServer,
        baselineStatusUpdatedAt,
        hasExplicitStatusFile,
      })
      if (action === 'ignore') {
        if (status.mode !== 'error') showedErrorSplash = false
        return
      }
      if (status.mode === 'error') {
        if (!showedErrorSplash && mainWindow && !mainWindow.isDestroyed()) {
          showedErrorSplash = true
          appUrl = null
          showWindow()
          await mainWindow.loadFile(splashHtmlPath)
        }
        return
      }
      if (status.mode !== 'stopped') {
        showedErrorSplash = false
        return
      }
      if (attachedToExistingServer && !hasExplicitStatusFile && appUrl) {
        const stillAlive = await probeOrinServer(appUrl)
        if (stillAlive) return
      }
      closing = true
      stopLauncherLifecycle()
      stopUpdateScheduler()
      clearUnresponsiveTimer()
      clearReloadTimer()
      destroyTray()
      orinPcWindow.destroyIfOpen()
      if (mainWindow && !mainWindow.isDestroyed()) mainWindow.destroy()
      app.quit()
    } catch (err) {
      console.error('[orin-desktop] watchLauncherLifecycle failed:', err)
    }
  }, 700)
}

async function requestShutdown() {
  const status = (await readStatus()) || lastStartupStatus
  const shutdownPath = (status && typeof status.shutdown_file === 'string' && status.shutdown_file)
    || (statusRunDir ? path.join(statusRunDir, 'stop.request') : null)
  if (shutdownPath) {
    try {
      await fs.writeFile(shutdownPath, `${process.pid} ${new Date().toISOString()}\n`, 'utf8')
    } catch {
      // The launcher may already have exited. Its normal logs remain the source
      // of diagnostic detail; closing a window must never be blocked by it.
    }
  }
}

function fromSplash(event) {
  return Boolean(event && event.senderFrame && isSplashFrameUrl(event.senderFrame.url, splashHtmlPath))
}

function fromApp(event) {
  return Boolean(event && event.senderFrame && isLocalOrinUrl(event.senderFrame.url))
}

function argumentValue(name) {
  return argumentValueFrom(process.argv, name)
}
