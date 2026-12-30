// The visible UI is just the animated mascot and "Aguarde…". Technical detail
// (service states, launcher messages) is only surfaced behind "Ver detalhes" when startup fails.
const SERVICE_LABELS = {
  database: 'Banco de dados',
  migrations: 'Atualizações',
  backend: 'API local',
  health: 'Verificação',
  ready: 'Aplicação',
  worker: 'Worker',
  scheduler: 'Agendador',
  frontend: 'Interface',
}

const card = document.querySelector('.splash')
const title = document.querySelector('#title')
const waitLabel = document.querySelector('#wait-label')
const failure = document.querySelector('#failure')
const details = document.querySelector('#details')
const toggle = document.querySelector('#toggle-details')
const exportBtn = document.querySelector('#export-diagnostics')
const exportStatus = document.querySelector('#export-status')
const dbWarning = document.querySelector('#db-warning')
let loadingApp = false
let refreshing = false

document.querySelector('#retry').addEventListener('click', async () => {
  loadingApp = false
  card.dataset.phase = 'starting'
  failure.hidden = true
  waitLabel.textContent = 'Reiniciando o Orin'
  await window.orinDesktop.retry()
})
document.querySelector('#open-logs').addEventListener('click', () => window.orinDesktop.openLogs())
if (exportBtn) {
  exportBtn.addEventListener('click', async () => {
    exportBtn.disabled = true
    exportBtn.textContent = 'Exportando…'
    if (exportStatus) {
      exportStatus.hidden = false
      exportStatus.textContent = 'Coletando diagnóstico…'
    }
    try {
      const result = await window.orinDesktop.exportDiagnostics()
      if (exportStatus) {
        exportStatus.hidden = false
        exportStatus.textContent = result && result.ok
          ? `Diagnóstico salvo em ${result.path}`
          : (result && result.error) || 'Não foi possível exportar o diagnóstico.'
      }
    } catch {
      if (exportStatus) {
        exportStatus.hidden = false
        exportStatus.textContent = 'Não foi possível exportar o diagnóstico.'
      }
    } finally {
      exportBtn.disabled = false
      exportBtn.textContent = 'Exportar diagnóstico'
    }
  })
}
document.querySelector('#close').addEventListener('click', () => window.orinDesktop.close())
toggle.addEventListener('click', () => {
  const open = details.hidden
  details.hidden = !open
  toggle.setAttribute('aria-expanded', String(open))
  toggle.textContent = open ? 'Ocultar detalhes' : 'Ver detalhes'
})

async function refresh() {
  if (refreshing) return
  refreshing = true
  try {
    const status = await window.orinDesktop.startupStatus()
    if (!status) return
    render(status)
    if (status.mode === 'ready' && status.url && !loadingApp) {
      loadingApp = true
      const targetUrl = status.url
      const delayMs = status.attached_existing ? 50 : 420
      setTimeout(async () => {
        try {
          const ok = await window.orinDesktop.loadApp(targetUrl)
          if (!ok) {
            loadingApp = false
          }
        } catch {
          loadingApp = false
        }
      }, delayMs)
    }
  } catch {
    // Keep polling on transient IPC errors instead of freezing on "Aguarde...".
  } finally {
    refreshing = false
  }
}

function render(status) {
  if (dbWarning) {
    if (typeof status.db_warning === 'string' && status.db_warning.trim().length > 0) {
      dbWarning.textContent = status.db_warning.trim()
      dbWarning.hidden = false
    } else {
      dbWarning.hidden = true
    }
  }
  const services = status.services && typeof status.services === 'object' ? status.services : {}
  const entries = Object.entries(services)
  const failed = entries.some(([, s]) => s && s.state === 'error')
  const phase = status.mode === 'error' || failed ? 'error' : status.mode === 'stopped' ? 'stopped' : status.mode === 'ready' ? 'ready' : 'starting'
  showPhase(phase, status, entries)
}

function showPhase(phase, status, entries) {
  const bad = phase === 'error' || phase === 'stopped'
  card.dataset.phase = bad ? 'error' : phase
  failure.hidden = !bad
  title.textContent = phase === 'stopped' ? 'Orin encerrado' : 'Não foi possível iniciar o Orin'
  if (!bad) {
    // The backup before a database update takes minutes on a large database: say so instead of only "Aguarde".
    const update = (entries || []).find(([id]) => id === 'migrations')?.[1]
    const busy = update && update.state === 'starting' && typeof update.detail === 'string' && /backup/i.test(update.detail)
    waitLabel.textContent = busy ? update.detail.replace(/\.+(?=$| \()/, '') : 'Aguarde'
    return
  }
  const lines = [status.message || (phase === 'stopped' ? 'A inicialização foi cancelada.' : 'Algo impediu o Orin de iniciar.')]
  for (const [id, s] of entries || []) {
    if (!s) continue
    lines.push(`${SERVICE_LABELS[id] || id}: ${s.state || 'pending'}${s.detail ? ` — ${s.detail}` : ''}`)
  }
  details.textContent = lines.join('\n')
}

async function pollLoop() {
  await refresh()
  setTimeout(pollLoop, 350)
}

void pollLoop()
