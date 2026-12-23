import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import http from 'node:http'
import net from 'node:net'
import { join, resolve } from 'node:path'
import process from 'node:process'
import { clearTimeout, setTimeout } from 'node:timers'

const RESERVED_PORTS = new Set([4173, 5173, 8000, 8080])

/**
 * Finds an available ephemeral TCP port on 127.0.0.1, avoiding reserved dev ports (like 4173).
 * @param {number} [preferredPort]
 * @returns {Promise<number>}
 */
export async function findFreePort(preferredPort) {
  if (preferredPort !== undefined && preferredPort !== null) {
    return Number(preferredPort)
  }
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const port = await new Promise((resolvePort, rejectPort) => {
      const srv = net.createServer()
      srv.unref()
      srv.on('error', rejectPort)
      srv.listen(0, '127.0.0.1', () => {
        const addr = srv.address()
        const selected = typeof addr === 'object' && addr ? addr.port : 0
        srv.close((err) => {
          if (err) rejectPort(err)
          else resolvePort(selected)
        })
      })
    })
    if (port > 0 && !RESERVED_PORTS.has(port)) {
      return port
    }
  }
  throw new Error('Could not find an available TCP port on 127.0.0.1')
}

/**
 * Checks whether http://127.0.0.1:<port>/ responds with HTTP < 500.
 * @param {string} url
 * @returns {Promise<boolean>}
 */
function probeUrl(url) {
  return new Promise((resolveProbe) => {
    const req = http.get(url, { timeout: 1500 }, (res) => {
      res.resume()
      resolveProbe((res.statusCode ?? 500) < 500)
    })
    req.on('error', () => resolveProbe(false))
    req.on('timeout', () => {
      req.destroy()
      resolveProbe(false)
    })
  })
}

/**
 * Terminates a child process and its descendants cleanly (Windows-safe).
 * Only kills the PID spawned by this server handle.
 * @param {import('node:child_process').ChildProcess} child
 */
async function terminateProcessTree(child) {
  if (!child || child.exitCode !== null || child.killed) return
  const pid = child.pid
  if (!pid) return

  if (process.platform === 'win32') {
    await new Promise((resolveKill) => {
      const killer = spawn('taskkill', ['/pid', String(pid), '/T', '/F'], {
        stdio: 'ignore',
        windowsHide: true,
      })
      killer.on('exit', () => resolveKill(undefined))
      killer.on('error', () => {
        try {
          child.kill('SIGKILL')
        } catch {
          // ignore
        }
        resolveKill(undefined)
      })
    })
    return
  }

  try {
    child.kill('SIGTERM')
  } catch {
    return
  }

  await new Promise((resolveWait) => {
    const timer = setTimeout(() => {
      try {
        child.kill('SIGKILL')
      } catch {
        // ignore
      }
      resolveWait(undefined)
    }, 3000)
    child.once('exit', () => {
      clearTimeout(timer)
      resolveWait(undefined)
    })
  })
}

/**
 * Starts an isolated Vite dev server for a given frontend root with `--strictPort` and `VITE_AUTH_MODE=''`.
 * Never reuses an existing server.
 *
 * @param {{ root: string; port?: number; timeoutMs?: number }} options
 * @returns {Promise<{ url: string; port: number; root: string; stop: () => Promise<void> }>}
 */
export async function startViteServer({ root, port, timeoutMs = 45_000 }) {
  const frontendRoot = resolve(root)
  const viteBin = join(frontendRoot, 'node_modules', 'vite', 'bin', 'vite.js')
  if (!existsSync(viteBin)) {
    throw new Error(`Vite binary not found at ${viteBin}. Ensure --root points to a frontend directory with node_modules installed.`)
  }

  const chosenPort = await findFreePort(port)
  const url = `http://127.0.0.1:${chosenPort}`
  const env = {
    ...process.env,
    VITE_AUTH_MODE: '',
    FORCE_COLOR: '0',
    NO_COLOR: '1',
  }

  const child = spawn(
    process.execPath,
    [viteBin, '--host', '127.0.0.1', '--port', String(chosenPort), '--strictPort'],
    {
      cwd: frontendRoot,
      env,
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
    },
  )

  const logs = []
  const captureLog = (chunk) => {
    const text = String(chunk)
    logs.push(text)
    if (logs.length > 60) logs.shift()
  }
  child.stdout?.on('data', captureLog)
  child.stderr?.on('data', captureLog)

  let stopped = false
  const stop = async () => {
    if (stopped) return
    stopped = true
    process.off('SIGINT', onSignal)
    process.off('SIGTERM', onSignal)
    await terminateProcessTree(child)
  }

  const onSignal = () => {
    void stop().finally(() => process.exit(130))
  }
  process.on('SIGINT', onSignal)
  process.on('SIGTERM', onSignal)

  let earlyExit = null
  child.once('exit', (code, signal) => {
    earlyExit = { code, signal }
  })

  const deadline = Date.now() + timeoutMs
  while (Date.now() < deadline) {
    if (earlyExit) {
      await stop()
      throw new Error(
        `Vite server exited early (code=${earlyExit.code}, signal=${earlyExit.signal}) on port ${chosenPort}:\n${logs.join('')}`,
      )
    }
    if (await probeUrl(url)) {
      return { url, port: chosenPort, root: frontendRoot, stop }
    }
    await new Promise((resolveSleep) => setTimeout(resolveSleep, 250))
  }

  await stop()
  throw new Error(`Timed out waiting for Vite server at ${url} after ${timeoutMs}ms:\n${logs.join('')}`)
}
