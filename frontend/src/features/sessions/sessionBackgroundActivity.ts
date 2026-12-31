import { useEffect, useState } from 'react'
import type { ApiClient } from '../../api/client'
import {
  getRunningSubagents,
  getSubagentHealth,
  subscribeRunningSubagents,
} from '../conversations/liveSubagentsStore'
import type { SessionStoreSnapshot } from './sessionStore'

export const ACTIVE_SESSION_STATES: ReadonlySet<string> = new Set([
  'queued',
  'starting',
  'running',
  'streaming',
  'cancelling',
])

export type ConversationBackgroundActivity = {
  runningSubagents: number
  stalledSubagents: number
  runningProcesses: number
  updatedAt: number
}

export type EffectiveSessionActivity = {
  state: string
  reason: string | null
  hasActivity: boolean
  hasBackgroundWork: boolean
  runningSubagents: number
  stalledSubagents: number
  runningProcesses: number
}

type SessionActivitySnapshot = Pick<SessionStoreSnapshot, 'states' | 'backgroundActivity'>

const MAX_WATCHED_CONVERSATIONS = 24
const MAX_TASKS_WATCHED_CONVERSATIONS = 8
const MAX_CONCURRENT_REQUESTS = 1
const SUBAGENT_POLL_INTERVAL_MS = 10_000
const SUBAGENT_INITIAL_STAGGER_MS = 150
const TASKS_POLL_ACTIVE_INTERVAL_MS = 25_000
const TASKS_POLL_IDLE_INTERVAL_MS = 60_000
const TASKS_INITIAL_DELAY_MS = 1_500
const TASKS_INITIAL_STAGGER_MS = 500
const FOCUS_REFRESH_THROTTLE_MS = 8_000
const FOCUS_REFRESH_STAGGER_MS = 250
const NOT_FOUND_BACKOFF_MS = 120_000
const CONVERSATION_LOAD_RESUME_DELAY_MS = 350
const TRANSIENT_FAILURE_RESET_THRESHOLD = 2

const ACTIVE_PROCESS_STATUSES: ReadonlySet<string> = new Set([
  'running',
  'starting',
  'queued',
])

function sanitizeCount(value: number | null | undefined): number {
  if (typeof value !== 'number' || !Number.isFinite(value) || value <= 0) return 0
  return Math.floor(value)
}

function normalizeConversationIds(ids: readonly string[]): string[] {
  const out: string[] = []
  const seen = new Set<string>()
  for (const raw of ids) {
    if (typeof raw !== 'string') continue
    const id = raw.trim()
    if (!id || seen.has(id)) continue
    seen.add(id)
    out.push(id)
  }
  return out
}

// ---------- Activity formatting & resolution ----------

function formatBackgroundPart(subCount: number, procCount: number): string | null {
  if (subCount > 0 && procCount > 0) {
    const subLabel = subCount === 1 ? '1 subagente' : `${subCount} subagentes`
    const procLabel =
      procCount === 1 ? '1 processo em segundo plano' : `${procCount} processos em segundo plano`
    return `${subLabel} e ${procLabel}`
  }
  if (subCount > 0) {
    return subCount === 1 ? '1 subagente trabalhando' : `${subCount} subagentes trabalhando`
  }
  if (procCount > 0) {
    return procCount === 1 ? '1 processo em segundo plano' : `${procCount} processos em segundo plano`
  }
  return null
}

/**
 * Formats a human-readable pt-BR description for the active session dot/tooltip.
 *
 * In Orin's backend (`background_watchdog.py` / `background_agents.py`),
 * `running_subagents` (running/queued healthy or slow) and `stalled_subagents`
 * are disjoint counts, so total active subagents is their sum without double-counting.
 */
export function formatSessionActivityReason(input: {
  mainActive: boolean
  waitingUser?: boolean
  runningSubagents: number
  stalledSubagents?: number
  runningProcesses: number
}): string | null {
  const mainActive = Boolean(input.mainActive)
  const waitingUser = Boolean(input.waitingUser)
  const subCount = sanitizeCount(input.runningSubagents) + sanitizeCount(input.stalledSubagents)
  const procCount = sanitizeCount(input.runningProcesses)

  if (waitingUser) {
    const bgPart = formatBackgroundPart(subCount, procCount)
    return bgPart ? `Aguardando sua resposta · ${bgPart}` : 'Aguardando sua resposta'
  }

  if (!mainActive && subCount === 0 && procCount === 0) {
    return null
  }

  if (mainActive) {
    if (subCount === 0 && procCount === 0) {
      return 'Agente principal trabalhando'
    }
    if (subCount > 0 && procCount === 0) {
      const subPart =
        subCount === 1 ? '1 subagente trabalhando' : `${subCount} subagentes trabalhando`
      return `Agente principal e ${subPart}`
    }
    if (subCount === 0 && procCount > 0) {
      const procPart =
        procCount === 1 ? '1 processo em segundo plano' : `${procCount} processos em segundo plano`
      return `Agente principal e ${procPart}`
    }
    const subLabel = subCount === 1 ? '1 subagente' : `${subCount} subagentes`
    const procLabel =
      procCount === 1 ? '1 processo em segundo plano' : `${procCount} processos em segundo plano`
    return `Agente principal, ${subLabel} e ${procLabel}`
  }

  return formatBackgroundPart(subCount, procCount)
}

// ---------- Store bridge (acyclic: sessionStore subscribes to this module) ----------

type BackgroundActivityListener = (
  next: Readonly<Record<string, ConversationBackgroundActivity>>,
) => void

let backgroundActivityMap: Readonly<Record<string, ConversationBackgroundActivity>> = {}
const backgroundActivityListeners = new Set<BackgroundActivityListener>()
let sessionSnapshotReader: (() => SessionActivitySnapshot) | null = null

export function getBackgroundActivityMap(): Readonly<Record<string, ConversationBackgroundActivity>> {
  return backgroundActivityMap
}

export function subscribeBackgroundActivity(listener: BackgroundActivityListener): () => void {
  backgroundActivityListeners.add(listener)
  return () => {
    backgroundActivityListeners.delete(listener)
  }
}

export function registerSessionSnapshotReader(reader: () => SessionActivitySnapshot): void {
  sessionSnapshotReader = reader
}

function emitBackgroundActivity(
  next: Readonly<Record<string, ConversationBackgroundActivity>>,
): void {
  backgroundActivityMap = next
  for (const listener of backgroundActivityListeners) {
    listener(backgroundActivityMap)
  }
}

function readDefaultSessionSnapshot(): SessionActivitySnapshot {
  if (sessionSnapshotReader) return sessionSnapshotReader()
  return { states: {}, backgroundActivity: backgroundActivityMap }
}

export function resolveSessionActivity(
  sessionId: string,
  rawState: string | undefined,
  snapshot?: SessionStoreSnapshot | SessionActivitySnapshot,
): EffectiveSessionActivity {
  const snap = snapshot ?? readDefaultSessionSnapshot()
  const normalizedRaw = typeof rawState === 'string' && rawState.length > 0 ? rawState : undefined
  const baseState = normalizedRaw ?? snap.states[sessionId] ?? 'idle'
  const bg = snap.backgroundActivity[sessionId]

  const runningSubagents = sanitizeCount(bg?.runningSubagents)
  const stalledSubagents = sanitizeCount(bg?.stalledSubagents)
  const runningProcesses = sanitizeCount(bg?.runningProcesses)
  const activeSubagents = runningSubagents + stalledSubagents

  const mainActive = ACTIVE_SESSION_STATES.has(baseState)
  const waitingUser = baseState === 'waiting_user'
  const hasBackgroundWork = activeSubagents > 0 || runningProcesses > 0
  const hasActivity = mainActive || hasBackgroundWork
  const state = waitingUser ? 'waiting_user' : hasActivity ? 'running' : baseState
  const reason = formatSessionActivityReason({
    mainActive,
    waitingUser,
    runningSubagents,
    stalledSubagents,
    runningProcesses,
  })

  return {
    state,
    reason,
    hasActivity,
    hasBackgroundWork,
    runningSubagents,
    stalledSubagents,
    runningProcesses,
  }
}

export function reportConversationBackgroundActivity(
  conversationId: string,
  partial: Partial<
    Pick<
      ConversationBackgroundActivity,
      'runningSubagents' | 'stalledSubagents' | 'runningProcesses'
    >
  >,
): void {
  const id = typeof conversationId === 'string' ? conversationId.trim() : ''
  if (!id) return

  const prev = backgroundActivityMap[id]
  const nextRunningSubagents =
    partial.runningSubagents !== undefined
      ? sanitizeCount(partial.runningSubagents)
      : (prev?.runningSubagents ?? 0)
  const nextStalledSubagents =
    partial.stalledSubagents !== undefined
      ? sanitizeCount(partial.stalledSubagents)
      : (prev?.stalledSubagents ?? 0)
  const nextRunningProcesses =
    partial.runningProcesses !== undefined
      ? sanitizeCount(partial.runningProcesses)
      : (prev?.runningProcesses ?? 0)

  if (
    prev &&
    prev.runningSubagents === nextRunningSubagents &&
    prev.stalledSubagents === nextStalledSubagents &&
    prev.runningProcesses === nextRunningProcesses
  ) {
    return
  }

  if (
    !prev &&
    nextRunningSubagents === 0 &&
    nextStalledSubagents === 0 &&
    nextRunningProcesses === 0
  ) {
    return
  }

  const prevRunningProcesses = prev?.runningProcesses ?? 0

  emitBackgroundActivity({
    ...backgroundActivityMap,
    [id]: {
      runningSubagents: nextRunningSubagents,
      stalledSubagents: nextStalledSubagents,
      runningProcesses: nextRunningProcesses,
      updatedAt: Date.now(),
    },
  })

  if (
    prevRunningProcesses === 0 &&
    nextRunningProcesses > 0 &&
    pollEntries.has(id) &&
    !isDocumentHidden() &&
    !isPausedForConversationLoad()
  ) {
    scheduleNextTick()
  }
}

function removeConversationBackgroundActivity(conversationId: string): void {
  if (!(conversationId in backgroundActivityMap)) return
  const next = { ...backgroundActivityMap }
  delete next[conversationId]
  emitBackgroundActivity(next)
}

export function clearConversationBackgroundActivity(conversationId?: string): void {
  if (conversationId !== undefined) {
    const id = conversationId.trim()
    if (!id) return
    const entry = pollEntries.get(id)
    if (entry) {
      entry.subagentsFailures = 0
      entry.tasksFailures = 0
    }
    removeConversationBackgroundActivity(id)
    return
  }

  for (const entry of pollEntries.values()) {
    entry.subagentsFailures = 0
    entry.tasksFailures = 0
    entry.subagentsNotFoundUntil = 0
  }
  conversationLoadPriorityCount = 0
  clearLoadPriorityResumeTimer()
  lastResumeRefreshAt = Number.NEGATIVE_INFINITY
  if (Object.keys(backgroundActivityMap).length > 0) {
    emitBackgroundActivity({})
  }
}

// ---------- Endpoint parsers ----------

function parseSubagentModeCounts(value: unknown): {
  runningSubagents: number
  stalledSubagents: number
} {
  if (!value || typeof value !== 'object') {
    return { runningSubagents: 0, stalledSubagents: 0 }
  }
  const data = value as Record<string, unknown>
  const rawRunning =
    typeof data.running_subagents === 'number'
      ? data.running_subagents
      : typeof data.runningSubagents === 'number'
        ? data.runningSubagents
        : 0
  const rawStalled =
    typeof data.stalled_subagents === 'number'
      ? data.stalled_subagents
      : typeof data.stalledSubagents === 'number'
        ? data.stalledSubagents
        : 0
  return {
    runningSubagents: sanitizeCount(rawRunning),
    stalledSubagents: sanitizeCount(rawStalled),
  }
}

export type BackgroundTaskDescriptor = {
  command?: string | null
  cmd?: string | null
  label?: string | null
  description?: string | null
  kind?: string | null
  url?: string | null
  status?: string | null
}

const MAX_COMMAND_UNWRAP_DEPTH = 3

const SHELL_WRAPPERS: ReadonlySet<string> = new Set([
  'sh',
  'bash',
  'zsh',
  'dash',
  'ash',
  'ksh',
])

const POWERSHELL_WRAPPERS: ReadonlySet<string> = new Set(['powershell', 'pwsh'])

const TRANSPARENT_EXEC_PREFIXES: ReadonlySet<string> = new Set([
  'nohup',
  'exec',
  'setsid',
  'command',
  'time',
  'winpty',
  'call',
])

const DIRECT_LONG_LIVED_SERVICES: ReadonlySet<string> = new Set([
  'websockify',
  'novnc',
  'novnc_proxy',
  'novnc_server',
  'x11vnc',
  'vncserver',
  'tigervnc',
  'tigervncserver',
  'xtigervnc',
  'xvfb',
  'sshuttle',
  'ngrok',
  'localtunnel',
  'chisel',
  'frpc',
  'uvicorn',
  'gunicorn',
  'nodemon',
  'live-server',
  'start-storybook',
])

const PYTHON_LONG_LIVED_MODULES: ReadonlySet<string> = new Set([
  'http.server',
  'uvicorn',
  'gunicorn',
  'websockify',
  'sshuttle',
])

const PACKAGE_MANAGERS: ReadonlySet<string> = new Set(['npm', 'pnpm', 'yarn', 'bun'])

const PACKAGE_RUNNERS: ReadonlySet<string> = new Set(['npx', 'pnpx', 'bunx'])

const LONG_LIVED_PKG_SCRIPTS: ReadonlySet<string> = new Set([
  'dev',
  'start',
  'serve',
  'preview',
])

const INFO_ONLY_FLAGS: ReadonlySet<string> = new Set(['--version', '-v', '-V', '--help', '-h'])

const SSH_TUNNEL_SHORT_FLAGS: ReadonlySet<string> = new Set(['N', 'L', 'R', 'D'])

const SSH_ARG_SHORT_FLAGS: ReadonlySet<string> = new Set([
  'B',
  'b',
  'c',
  'E',
  'e',
  'F',
  'I',
  'i',
  'J',
  'l',
  'm',
  'O',
  'o',
  'p',
  'Q',
  'S',
  'W',
  'w',
])

const PKG_MANAGER_ARG_FLAGS: ReadonlySet<string> = new Set([
  '--prefix',
  '-C',
  '--cwd',
  '--dir',
  '--filter',
  '-F',
  '-w',
  '--workspace',
  '--config',
  '--registry',
  '--loglevel',
])

const VITE_ARG_FLAGS: ReadonlySet<string> = new Set([
  '-c',
  '--config',
  '--base',
  '-l',
  '--logLevel',
  '-m',
  '--mode',
  '--port',
  '--outDir',
  '--assetsDir',
])

const FLASK_ARG_FLAGS: ReadonlySet<string> = new Set(['-A', '--app', '-e', '--env-file'])

const PHP_ARG_FLAGS: ReadonlySet<string> = new Set([
  '-c',
  '-d',
  '-f',
  '-r',
  '-B',
  '-R',
  '-F',
  '-E',
  '-t',
  '-z',
])

const CLOUDFLARED_ARG_FLAGS: ReadonlySet<string> = new Set([
  '--config',
  '--loglevel',
  '--transport-loglevel',
  '--logfile',
  '--origincert',
  '--pidfile',
  '--metrics',
  '--protocol',
  '--region',
])

const ENV_ASSIGNMENT_RE = /^[A-Za-z_][A-Za-z0-9_]*=/
const PYTHON_BIN_RE = /^(?:python(?:\d+(?:\.\d+)*)?|py)$/

function readTrimmedString(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function normalizeExecutableName(token: string): string {
  const trimmed = token.trim()
  if (!trimmed) return ''
  const parts = trimmed.split(/[\\/]/)
  const base = (parts[parts.length - 1] ?? '').toLowerCase()
  return base.replace(/\.(exe|cmd|bat|ps1|sh)$/i, '')
}

function splitCommandSegments(raw: string): string[][] {
  const segments: string[][] = []
  let currentSegment: string[] = []
  let currentToken = ''
  let hasToken = false
  let quote: '"' | "'" | null = null

  const pushToken = () => {
    if (!hasToken) return
    currentSegment.push(currentToken)
    currentToken = ''
    hasToken = false
  }

  const pushSegment = () => {
    pushToken()
    if (currentSegment.length > 0) {
      segments.push(currentSegment)
      currentSegment = []
    }
  }

  for (let i = 0; i < raw.length; i += 1) {
    const ch = raw[i]
    if (quote !== null) {
      if (ch === quote) {
        quote = null
        continue
      }
      if (quote === '"' && ch === '\\' && i + 1 < raw.length && raw[i + 1] === '"') {
        currentToken += '"'
        hasToken = true
        i += 1
        continue
      }
      currentToken += ch
      hasToken = true
      continue
    }

    if (ch === '"' || ch === "'") {
      quote = ch
      hasToken = true
      continue
    }

    if (/\s/.test(ch)) {
      pushToken()
      continue
    }

    if (ch === ';' || ch === '\n' || ch === '\r') {
      pushSegment()
      continue
    }

    if (ch === '&' || ch === '|') {
      if (raw[i + 1] === ch) {
        pushSegment()
        i += 1
        continue
      }
      if (ch === '|') {
        pushSegment()
        continue
      }
    }

    currentToken += ch
    hasToken = true
  }

  pushSegment()
  return segments
}

function stripLeadingWrappers(tokens: readonly string[]): string[] {
  let idx = 0
  while (idx < tokens.length) {
    const token = tokens[idx]
    if (ENV_ASSIGNMENT_RE.test(token)) {
      idx += 1
      continue
    }
    const bin = normalizeExecutableName(token)
    if (TRANSPARENT_EXEC_PREFIXES.has(bin)) {
      idx += 1
      continue
    }
    if (bin === 'env') {
      idx += 1
      while (idx < tokens.length) {
        const arg = tokens[idx]
        if (ENV_ASSIGNMENT_RE.test(arg)) {
          idx += 1
          continue
        }
        if (arg === '-u' || arg === '-C' || arg === '--unset' || arg === '--chdir') {
          idx += 2
          continue
        }
        if (arg.startsWith('-')) {
          idx += 1
          continue
        }
        break
      }
      continue
    }
    if (bin === 'cross-env') {
      idx += 1
      while (idx < tokens.length && ENV_ASSIGNMENT_RE.test(tokens[idx])) {
        idx += 1
      }
      continue
    }
    if (bin === 'stdbuf') {
      idx += 1
      while (idx < tokens.length && tokens[idx].startsWith('-')) {
        const arg = tokens[idx]
        idx += arg.length === 2 && (arg === '-i' || arg === '-o' || arg === '-e') ? 2 : 1
      }
      continue
    }
    if (bin === 'nice') {
      idx += 1
      if (idx < tokens.length && (tokens[idx] === '-n' || tokens[idx] === '--adjustment')) {
        idx += 2
      } else if (idx < tokens.length && /^-\d+$/.test(tokens[idx])) {
        idx += 1
      }
      continue
    }
    if (bin === 'sudo') {
      idx += 1
      while (idx < tokens.length && tokens[idx].startsWith('-')) {
        const arg = tokens[idx]
        idx += arg === '-u' || arg === '-g' || arg === '-C' || arg === '-p' ? 2 : 1
      }
      continue
    }
    break
  }
  return tokens.slice(idx)
}

function hasOnlyInfoArgs(args: readonly string[]): boolean {
  if (args.length === 0) return false
  return args.some((arg) => INFO_ONLY_FLAGS.has(arg)) || args[0] === 'version' || args[0] === 'help'
}

function hasWatchFlag(args: readonly string[]): boolean {
  for (const raw of args) {
    const lower = raw.toLowerCase()
    if (lower === '--watch') return true
    if (lower.startsWith('--watch=')) {
      const value = lower.slice('--watch='.length)
      if (value !== 'false' && value !== '0' && value !== 'no' && value !== 'off') {
        return true
      }
    }
  }
  return false
}

function isSshTunnelArgs(bin: string, args: readonly string[]): boolean {
  const isAutossh = bin === 'autossh'
  let skipNext = false
  for (const token of args) {
    if (skipNext) {
      skipNext = false
      continue
    }
    if (token === '--') break
    if (!token.startsWith('-') || token === '-') {
      // First positional argument is the destination host; everything after is the remote command.
      break
    }
    if (token.startsWith('--')) continue

    const flags = token.slice(1)
    for (let i = 0; i < flags.length; i += 1) {
      const ch = flags[i]
      if (SSH_TUNNEL_SHORT_FLAGS.has(ch)) {
        return true
      }
      if (SSH_ARG_SHORT_FLAGS.has(ch) || (isAutossh && ch === 'M')) {
        // Remaining characters in this token are the option argument, not further flags.
        if (i === flags.length - 1) {
          skipNext = true
        }
        break
      }
    }
  }
  return false
}

function isTailFollowArgs(args: readonly string[]): boolean {
  let skipNext = false
  for (const token of args) {
    if (skipNext) {
      skipNext = false
      continue
    }
    if (token === '--') break
    if (!token.startsWith('-') || token === '-') continue
    const lower = token.toLowerCase()
    if (lower === '--follow') return true
    if (lower.startsWith('--follow=')) {
      const val = lower.slice('--follow='.length)
      return val !== 'false' && val !== 'none' && val !== '0'
    }
    if (token.startsWith('--')) {
      if (
        lower === '--lines' ||
        lower === '--bytes' ||
        lower === '--pid' ||
        lower === '--sleep-interval' ||
        lower === '--max-unchanged-stats'
      ) {
        skipNext = true
      }
      continue
    }
    const flags = token.slice(1)
    for (let i = 0; i < flags.length; i += 1) {
      const ch = flags[i]
      if (ch === 'f' || ch === 'F') return true
      if (ch === 'n' || ch === 'c' || ch === 's') {
        if (i === flags.length - 1) {
          skipNext = true
        }
        break
      }
    }
  }
  return false
}

function isGetContentWaitArgs(args: readonly string[]): boolean {
  for (const token of args) {
    const lower = token.toLowerCase()
    if (lower === '-wait' || lower === '-wait:$true') return true
  }
  return false
}

function isFlaskRunArgs(args: readonly string[]): boolean {
  let skipNext = false
  for (const token of args) {
    if (skipNext) {
      skipNext = false
      continue
    }
    if (token === '--') break
    if (FLASK_ARG_FLAGS.has(token)) {
      skipNext = true
      continue
    }
    if (token.startsWith('-')) continue
    return token.toLowerCase() === 'run'
  }
  return false
}

function isPhpBuiltInServerArgs(args: readonly string[]): boolean {
  let skipNext = false
  for (const token of args) {
    if (skipNext) {
      skipNext = false
      continue
    }
    if (token === '--') break
    if (!token.startsWith('-') || token === '-') break
    if (token === '-S' || (token.startsWith('-S') && token.length > 2)) {
      return true
    }
    if (token === '-r') return false
    if (PHP_ARG_FLAGS.has(token)) {
      skipNext = true
    }
  }
  return false
}

function isViteServerArgs(args: readonly string[]): boolean {
  let skipNext = false
  for (const token of args) {
    if (skipNext) {
      skipNext = false
      continue
    }
    if (INFO_ONLY_FLAGS.has(token)) return false
    if (token === '--') break
    if (VITE_ARG_FLAGS.has(token)) {
      skipNext = true
      continue
    }
    if (token.startsWith('-')) continue
    const sub = token.toLowerCase()
    if (sub === 'build' || sub === 'optimize') return false
  }
  return true
}

function isStorybookServerArgs(args: readonly string[]): boolean {
  if (hasOnlyInfoArgs(args)) return false
  for (const token of args) {
    if (token === '--') break
    if (token.startsWith('-')) continue
    const sub = token.toLowerCase()
    if (sub === 'build' || sub === 'init' || sub === 'upgrade' || sub === 'info') {
      return false
    }
    return true
  }
  return true
}

function isNextServerArgs(args: readonly string[]): boolean {
  for (const token of args) {
    if (token === '--') break
    if (token.startsWith('-')) continue
    const sub = token.toLowerCase()
    return sub === 'dev' || sub === 'start'
  }
  return false
}

function isLocaltunnelShortArgs(args: readonly string[]): boolean {
  for (const token of args) {
    const lower = token.toLowerCase()
    if (lower === '--port' || lower.startsWith('--port=') || lower === '-p' || /^-p\d+$/i.test(token)) {
      return true
    }
  }
  return false
}

function isCloudflaredTunnelArgs(args: readonly string[]): boolean {
  if (hasOnlyInfoArgs(args)) return false
  let skipNext = false
  for (const token of args) {
    if (skipNext) {
      skipNext = false
      continue
    }
    if (token === '--') break
    if (CLOUDFLARED_ARG_FLAGS.has(token.toLowerCase())) {
      skipNext = true
      continue
    }
    if (token.startsWith('-')) continue
    return token.toLowerCase() === 'tunnel'
  }
  return false
}

function evaluatePythonArgs(args: readonly string[]): 'service' | 'inline-code' | 'none' {
  let skipNext = false
  for (let i = 0; i < args.length; i += 1) {
    const token = args[i]
    if (skipNext) {
      skipNext = false
      continue
    }
    if (token === '--') break
    if (token === '-c' || (token.startsWith('-c') && token.length > 2)) {
      return 'inline-code'
    }
    if (token === '-m' || (token.startsWith('-m') && token.length > 2)) {
      const mod = (token.length > 2 ? token.slice(2) : (args[i + 1] ?? '')).trim().toLowerCase()
      const modArgs = token.length > 2 ? args.slice(i + 1) : args.slice(i + 2)
      if (!mod) return 'none'
      if (PYTHON_LONG_LIVED_MODULES.has(mod)) {
        return hasOnlyInfoArgs(modArgs) ? 'none' : 'service'
      }
      if (mod === 'flask') {
        return isFlaskRunArgs(modArgs) ? 'service' : 'none'
      }
      return 'none'
    }
    if (token === '-W' || token === '-X' || token === '--check-hash-based-pycs') {
      skipNext = true
      continue
    }
    if (token.startsWith('-')) continue

    const scriptBase = (token.split(/[\\/]/).pop() ?? '').toLowerCase()
    if (scriptBase === 'manage.py') {
      const rest = args.slice(i + 1)
      for (const arg of rest) {
        if (arg.startsWith('-')) continue
        return arg.toLowerCase() === 'runserver' ? 'service' : 'none'
      }
    }
    return 'none'
  }
  return 'none'
}

function unwrapSubcommand(tokens: readonly string[], depth: number): boolean {
  if (tokens.length === 0 || depth >= MAX_COMMAND_UNWRAP_DEPTH) return false
  if (tokens.length === 1) {
    return matchesLongLivedCommandString(tokens[0], depth + 1)
  }
  return matchesLongLivedSegment(tokens, depth + 1)
}

function matchesLongLivedSegment(rawTokens: readonly string[], depth: number): boolean {
  if (depth > MAX_COMMAND_UNWRAP_DEPTH) return false
  const tokens = stripLeadingWrappers(rawTokens)
  if (tokens.length === 0) return false

  const bin = normalizeExecutableName(tokens[0])
  const args = tokens.slice(1)
  if (!bin) return false

  // Shell wrappers (bash -lc "...", sh -c '...', cmd /c ..., powershell -Command ...)
  if (SHELL_WRAPPERS.has(bin)) {
    for (let i = 0; i < args.length; i += 1) {
      const arg = args[i]
      if (arg === '--') break
      if (arg.startsWith('-') && !arg.startsWith('--') && arg.slice(1).includes('c')) {
        const inner = args[i + 1]
        return inner ? matchesLongLivedCommandString(inner, depth + 1) : false
      }
    }
    return false
  }
  if (bin === 'cmd') {
    for (let i = 0; i < args.length; i += 1) {
      const lower = args[i].toLowerCase()
      if (lower === '/c' || lower === '/k') {
        return unwrapSubcommand(args.slice(i + 1), depth)
      }
    }
    return false
  }
  if (POWERSHELL_WRAPPERS.has(bin)) {
    for (let i = 0; i < args.length; i += 1) {
      const lower = args[i].toLowerCase()
      if (lower === '-c' || lower === '/c' || lower === '-command' || lower === '-cmd') {
        return unwrapSubcommand(args.slice(i + 1), depth)
      }
    }
    return false
  }

  // Package / environment runners (npx, pnpx, bunx, uv run, poetry run, pipx run)
  if (PACKAGE_RUNNERS.has(bin)) {
    let idx = 0
    while (idx < args.length) {
      const arg = args[idx]
      if (arg === '--') {
        idx += 1
        break
      }
      if (arg === '-p' || arg === '--package' || arg === '-c' || arg === '--call') {
        idx += 2
        continue
      }
      if (arg.startsWith('-')) {
        idx += 1
        continue
      }
      break
    }
    return unwrapSubcommand(args.slice(idx), depth)
  }
  if (bin === 'uv' || bin === 'poetry' || bin === 'pipx') {
    const runIdx = args.findIndex((arg) => !arg.startsWith('-'))
    if (runIdx >= 0 && args[runIdx].toLowerCase() === 'run') {
      let nextIdx = runIdx + 1
      while (nextIdx < args.length && args[nextIdx].startsWith('-')) {
        if (args[nextIdx] === '--') {
          nextIdx += 1
          break
        }
        nextIdx += 1
      }
      return unwrapSubcommand(args.slice(nextIdx), depth)
    }
  }

  // SSH / autossh tunnels (never flag plain `ssh host "command"` without tunnel flags)
  if (bin === 'ssh' || bin === 'autossh') {
    return isSshTunnelArgs(bin, args)
  }

  // Remote display, VNC, external tunnels, local servers
  if (DIRECT_LONG_LIVED_SERVICES.has(bin)) {
    return !hasOnlyInfoArgs(args)
  }
  if (bin === 'cloudflared') {
    return isCloudflaredTunnelArgs(args)
  }
  if (bin === 'lt') {
    return isLocaltunnelShortArgs(args)
  }
  if (bin === 'flask') {
    if (isFlaskRunArgs(args)) return true
  }
  if (bin === 'manage.py') {
    for (const arg of args) {
      if (arg.startsWith('-')) continue
      if (arg.toLowerCase() === 'runserver') return true
      break
    }
  }
  if (bin === 'php') {
    if (isPhpBuiltInServerArgs(args)) return true
  }
  if (bin === 'next') {
    if (isNextServerArgs(args)) return true
  }
  if (bin === 'vite') {
    if (isViteServerArgs(args)) return true
  }
  if (bin === 'storybook') {
    if (isStorybookServerArgs(args)) return true
  }
  if (bin === 'tail') {
    if (isTailFollowArgs(args)) return true
  }
  if (bin === 'get-content') {
    if (isGetContentWaitArgs(args)) return true
  }

  // Python modules (http.server, uvicorn, gunicorn, websockify, sshuttle, flask run) & manage.py runserver
  if (PYTHON_BIN_RE.test(bin)) {
    const pyResult = evaluatePythonArgs(args)
    if (pyResult === 'service') return true
    if (pyResult === 'inline-code') return false
  }

  // Node executing a known server binary directly (e.g. `node node_modules/vite/bin/vite.js`)
  if (bin === 'node' || bin === 'nodejs') {
    let skipNext = false
    for (let i = 0; i < args.length; i += 1) {
      const arg = args[i]
      if (skipNext) {
        skipNext = false
        continue
      }
      if (arg === '-e' || arg === '--eval' || arg === '-p' || arg === '--print') {
        return false
      }
      if (arg === '-r' || arg === '--require' || arg === '--import' || arg === '--loader') {
        skipNext = true
        continue
      }
      if (arg.startsWith('-')) continue
      const scriptName = normalizeExecutableName(arg).replace(/\.(cjs|mjs|js|ts)$/i, '')
      if (
        scriptName === 'vite' ||
        scriptName === 'next' ||
        scriptName === 'nodemon' ||
        scriptName === 'live-server' ||
        scriptName === 'storybook'
      ) {
        return unwrapSubcommand([scriptName, ...args.slice(i + 1)], depth)
      }
      break
    }
  }

  // Package manager scripts: (npm|pnpm|yarn|bun) (run )?(dev|start|serve|preview)
  if (PACKAGE_MANAGERS.has(bin)) {
    let idx = 0
    while (idx < args.length) {
      const arg = args[idx]
      if (arg === '--') break
      if (PKG_MANAGER_ARG_FLAGS.has(arg)) {
        idx += 2
        continue
      }
      if (arg.startsWith('-')) {
        idx += 1
        continue
      }
      break
    }
    const sub = (args[idx] ?? '').toLowerCase()
    if (sub === 'run' || sub === 'run-script') {
      let scriptIdx = idx + 1
      while (scriptIdx < args.length && args[scriptIdx].startsWith('-')) {
        scriptIdx += 1
      }
      const script = (args[scriptIdx] ?? '').toLowerCase()
      if (LONG_LIVED_PKG_SCRIPTS.has(script)) return true
    } else if (LONG_LIVED_PKG_SCRIPTS.has(sub)) {
      return true
    } else if (sub === 'exec' || (bin === 'bun' && sub === 'x')) {
      let execIdx = idx + 1
      while (execIdx < args.length && args[execIdx].startsWith('-')) {
        if (args[execIdx] === '--') {
          execIdx += 1
          break
        }
        execIdx += 1
      }
      if (unwrapSubcommand(args.slice(execIdx), depth)) return true
    }
  }

  // Generic continuous watchers (--watch)
  return hasWatchFlag(args)
}

function matchesLongLivedCommandString(raw: string, depth = 0): boolean {
  if (!raw || depth > MAX_COMMAND_UNWRAP_DEPTH) return false
  const segments = splitCommandSegments(raw)
  for (const segment of segments) {
    if (matchesLongLivedSegment(segment, depth)) {
      return true
    }
  }
  return false
}

/**
 * Returns `true` when an active background task represents a long-lived idle
 * service (preview server, SSH tunnel, remote display/VNC, external tunnel,
 * local dev server or file watcher) that should not keep the session activity
 * indicator pulsing as if work were still in progress.
 */
export function isLongLivedIdleServiceTask(
  task: BackgroundTaskDescriptor | Readonly<Record<string, unknown>> | null | undefined,
): boolean {
  if (!task || typeof task !== 'object') return false
  const raw = task as Record<string, unknown>

  const kind = readTrimmedString(raw.kind).toLowerCase()
  if (kind === 'preview') return true

  const url = readTrimmedString(raw.url)
  if (url.length > 0) return true

  const commandText =
    readTrimmedString(raw.command) ||
    readTrimmedString(raw.cmd) ||
    readTrimmedString(raw.label) ||
    readTrimmedString(raw.description)
  if (!commandText) return false

  return matchesLongLivedCommandString(commandText)
}

function parseRunningProcessCount(value: unknown): number {
  if (!value || typeof value !== 'object') return 0
  const data = value as Record<string, unknown>
  if (!Array.isArray(data.processes)) return 0
  let count = 0
  for (const item of data.processes) {
    if (!item || typeof item !== 'object') continue
    const raw = item as Record<string, unknown>
    const status = typeof raw.status === 'string' ? raw.status.trim().toLowerCase() : ''
    if (ACTIVE_PROCESS_STATUSES.has(status) && !isLongLivedIdleServiceTask(raw)) {
      count += 1
    }
  }
  return count
}

function extractErrorStatus(error: unknown): number | null {
  if (!error || typeof error !== 'object') return null
  const raw = (error as { status?: unknown }).status
  return typeof raw === 'number' && Number.isFinite(raw) ? raw : null
}

function isAbortError(error: unknown): boolean {
  if (!error || typeof error !== 'object') return false
  return (error as { name?: unknown }).name === 'AbortError'
}

// ---------- Global ref-counted polling coordinator ----------

type PollKind = 'subagents' | 'tasks'

type WatcherRegistration = {
  client: ApiClient
  ids: readonly string[]
  activeConversationId: string | null
}

type PollEntry = {
  conversationId: string
  client: ApiClient
  subagentsNextAt: number
  tasksNextAt: number
  subagentsNotFoundUntil: number
  subagentsInFlight: boolean
  tasksInFlight: boolean
  subagentsFailures: number
  tasksFailures: number
  subagentsController: AbortController | null
  tasksController: AbortController | null
  unsubscribeLiveSubagents: (() => void) | null
}

const watchers = new Map<symbol, WatcherRegistration>()
const pollEntries = new Map<string, PollEntry>()
const loadPriorityAbortedControllers = new WeakSet<AbortController>()
let watchedOrder: string[] = []
let inFlightCount = 0
let scheduleTimer: ReturnType<typeof setTimeout> | null = null
let loadPriorityResumeTimer: ReturnType<typeof setTimeout> | null = null
let conversationLoadPriorityCount = 0
let listenersAttached = false
let lastResumeRefreshAt = Number.NEGATIVE_INFINITY

function isDocumentHidden(): boolean {
  return typeof document !== 'undefined' && document.hidden === true
}

function clearScheduleTimer(): void {
  if (scheduleTimer !== null) {
    clearTimeout(scheduleTimer)
    scheduleTimer = null
  }
}

function clearLoadPriorityResumeTimer(): void {
  if (loadPriorityResumeTimer !== null) {
    clearTimeout(loadPriorityResumeTimer)
    loadPriorityResumeTimer = null
  }
}

function isPausedForConversationLoad(): boolean {
  return conversationLoadPriorityCount > 0 || loadPriorityResumeTimer !== null
}

function isTasksPollingEligible(conversationId: string, orderIndex: number): boolean {
  if (orderIndex < MAX_TASKS_WATCHED_CONVERSATIONS) return true
  return (backgroundActivityMap[conversationId]?.runningProcesses ?? 0) > 0
}

/**
 * Temporarily pauses background activity polling while a conversation snapshot
 * is loading so critical requests never contend for HTTP/1.1 connection slots.
 * Aborts any in-flight `/background-tasks` poll without counting failures or
 * resetting activity counts, and resumes polling 350ms after the last holder
 * releases.
 */
export function beginConversationLoadPriority(): () => void {
  let released = false
  const wasZero = conversationLoadPriorityCount === 0
  conversationLoadPriorityCount += 1
  clearLoadPriorityResumeTimer()

  if (wasZero) {
    clearScheduleTimer()
    for (const entry of pollEntries.values()) {
      if (entry.tasksInFlight && entry.tasksController) {
        loadPriorityAbortedControllers.add(entry.tasksController)
        entry.tasksController.abort()
      }
    }
  }

  return () => {
    if (released) return
    released = true
    conversationLoadPriorityCount = Math.max(0, conversationLoadPriorityCount - 1)
    if (conversationLoadPriorityCount === 0) {
      clearLoadPriorityResumeTimer()
      if (pollEntries.size > 0 && !isDocumentHidden()) {
        loadPriorityResumeTimer = setTimeout(() => {
          loadPriorityResumeTimer = null
          if (conversationLoadPriorityCount === 0 && pollEntries.size > 0 && !isDocumentHidden()) {
            pumpQueue()
          }
        }, CONVERSATION_LOAD_RESUME_DELAY_MS)
      }
    }
  }
}

function syncFromLiveSubagentsStore(conversationId: string): void {
  const runningSet = getRunningSubagents(conversationId)
  const health = getSubagentHealth(conversationId)
  const stalledCount = health.stalledIds.size
  let runningOnlyCount = 0
  for (const agentId of runningSet) {
    if (!health.stalledIds.has(agentId)) {
      runningOnlyCount += 1
    }
  }
  reportConversationBackgroundActivity(conversationId, {
    runningSubagents: runningOnlyCount,
    stalledSubagents: stalledCount,
  })
}

function disposePollEntry(entry: PollEntry): void {
  entry.subagentsController?.abort()
  entry.tasksController?.abort()
  entry.subagentsController = null
  entry.tasksController = null
  entry.unsubscribeLiveSubagents?.()
  entry.unsubscribeLiveSubagents = null
}

function handleVisibilityChange(): void {
  if (isDocumentHidden()) {
    clearScheduleTimer()
    clearLoadPriorityResumeTimer()
    return
  }
  triggerResumeRefresh()
}

function handleWindowFocus(): void {
  if (isDocumentHidden()) return
  triggerResumeRefresh()
}

function attachGlobalListeners(): void {
  if (listenersAttached) return
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', handleVisibilityChange)
  }
  if (typeof window !== 'undefined') {
    window.addEventListener('focus', handleWindowFocus)
  }
  listenersAttached = true
}

function detachGlobalListeners(): void {
  if (!listenersAttached) return
  if (typeof document !== 'undefined') {
    document.removeEventListener('visibilitychange', handleVisibilityChange)
  }
  if (typeof window !== 'undefined') {
    window.removeEventListener('focus', handleWindowFocus)
  }
  listenersAttached = false
}

function triggerResumeRefresh(): void {
  if (pollEntries.size === 0 || isDocumentHidden()) return
  const now = Date.now()
  if (now - lastResumeRefreshAt < FOCUS_REFRESH_THROTTLE_MS) {
    scheduleNextTick()
    return
  }
  lastResumeRefreshAt = now
  watchedOrder.forEach((id, idx) => {
    const entry = pollEntries.get(id)
    if (!entry) return
    if (entry.subagentsNotFoundUntil > now) return
    const targetAt = now + idx * FOCUS_REFRESH_STAGGER_MS
    if (!entry.subagentsInFlight && entry.subagentsNextAt > targetAt) {
      entry.subagentsNextAt = targetAt
    }
  })
  pumpQueue()
}

function scheduleNextTick(): void {
  clearScheduleTimer()
  if (pollEntries.size === 0 || isDocumentHidden() || isPausedForConversationLoad()) return

  let earliest = Number.POSITIVE_INFINITY
  for (let idx = 0; idx < watchedOrder.length; idx += 1) {
    const id = watchedOrder[idx]
    const entry = pollEntries.get(id)
    if (!entry) continue
    if (!entry.subagentsInFlight && entry.subagentsNextAt < earliest) {
      earliest = entry.subagentsNextAt
    }
    if (
      isTasksPollingEligible(id, idx) &&
      !entry.tasksInFlight &&
      entry.tasksNextAt < earliest
    ) {
      earliest = entry.tasksNextAt
    }
  }

  if (!Number.isFinite(earliest)) return
  const delayMs = Math.max(0, earliest - Date.now())
  scheduleTimer = setTimeout(() => {
    scheduleTimer = null
    pumpQueue()
  }, delayMs)
}

function findNextDueTask(now: number): { entry: PollEntry; kind: PollKind } | null {
  for (const id of watchedOrder) {
    const entry = pollEntries.get(id)
    if (!entry) continue
    if (!entry.subagentsInFlight && entry.subagentsNextAt <= now) {
      return { entry, kind: 'subagents' }
    }
  }
  for (let idx = 0; idx < watchedOrder.length; idx += 1) {
    const id = watchedOrder[idx]
    if (!isTasksPollingEligible(id, idx)) continue
    const entry = pollEntries.get(id)
    if (!entry) continue
    if (!entry.tasksInFlight && entry.tasksNextAt <= now) {
      return { entry, kind: 'tasks' }
    }
  }
  return null
}

function clearPartOrRemove(conversationId: string, kind: PollKind): void {
  const prev = backgroundActivityMap[conversationId]
  if (!prev) return
  const remainingRunningSub = kind === 'subagents' ? 0 : prev.runningSubagents
  const remainingStalledSub = kind === 'subagents' ? 0 : prev.stalledSubagents
  const remainingProcesses = kind === 'tasks' ? 0 : prev.runningProcesses
  if (remainingRunningSub === 0 && remainingStalledSub === 0 && remainingProcesses === 0) {
    removeConversationBackgroundActivity(conversationId)
    return
  }
  reportConversationBackgroundActivity(conversationId, {
    runningSubagents: remainingRunningSub,
    stalledSubagents: remainingStalledSub,
    runningProcesses: remainingProcesses,
  })
}

async function runPollTask(entry: PollEntry, kind: PollKind): Promise<void> {
  const { conversationId, client } = entry
  if (!client || typeof client.request !== 'function') return

  const controller = new AbortController()
  let slotReleased = false
  const releaseSlot = () => {
    if (slotReleased) return
    slotReleased = true
    inFlightCount = Math.max(0, inFlightCount - 1)
  }
  controller.signal.addEventListener('abort', releaseSlot, { once: true })

  if (kind === 'subagents') {
    entry.subagentsInFlight = true
    entry.subagentsController = controller
  } else {
    entry.tasksInFlight = true
    entry.tasksController = controller
  }
  inFlightCount += 1

  let notFound = false
  let abortedForPriority = false

  try {
    if (kind === 'subagents') {
      const counts = await client.request({
        path: `/v1/conversations/${encodeURIComponent(conversationId)}/subagents/mode`,
        method: 'GET',
        signal: controller.signal,
        parse: parseSubagentModeCounts,
      })
      if (controller.signal.aborted || pollEntries.get(conversationId) !== entry) return
      entry.subagentsFailures = 0
      entry.subagentsNotFoundUntil = 0
      reportConversationBackgroundActivity(conversationId, {
        runningSubagents: counts.runningSubagents,
        stalledSubagents: counts.stalledSubagents,
      })
    } else {
      const runningProcesses = await client.request({
        path: `/v1/conversations/${encodeURIComponent(conversationId)}/background-tasks`,
        query: { include_tails: 'false' },
        method: 'GET',
        signal: controller.signal,
        parse: parseRunningProcessCount,
      })
      if (controller.signal.aborted || pollEntries.get(conversationId) !== entry) return
      entry.tasksFailures = 0
      reportConversationBackgroundActivity(conversationId, {
        runningProcesses,
      })
    }
  } catch (error) {
    if (loadPriorityAbortedControllers.has(controller)) {
      abortedForPriority = true
      return
    }
    if (controller.signal.aborted || isAbortError(error)) return
    if (pollEntries.get(conversationId) !== entry) return

    const status = extractErrorStatus(error)
    if (status === 404 || status === 410) {
      notFound = true
      if (kind === 'subagents') entry.subagentsFailures = 0
      else entry.tasksFailures = 0
      clearPartOrRemove(conversationId, kind)
    } else if (kind === 'subagents') {
      entry.subagentsFailures += 1
      if (entry.subagentsFailures >= TRANSIENT_FAILURE_RESET_THRESHOLD) {
        reportConversationBackgroundActivity(conversationId, {
          runningSubagents: 0,
          stalledSubagents: 0,
        })
      }
    } else {
      entry.tasksFailures += 1
      if (entry.tasksFailures >= TRANSIENT_FAILURE_RESET_THRESHOLD) {
        reportConversationBackgroundActivity(conversationId, {
          runningProcesses: 0,
        })
      }
    }
  } finally {
    if (loadPriorityAbortedControllers.delete(controller)) {
      abortedForPriority = true
    }
    releaseSlot()
    if (kind === 'subagents') {
      if (entry.subagentsController === controller) entry.subagentsController = null
      entry.subagentsInFlight = false
      const nextAt = Date.now() + (notFound ? NOT_FOUND_BACKOFF_MS : SUBAGENT_POLL_INTERVAL_MS)
      entry.subagentsNextAt = nextAt
      if (notFound) {
        entry.subagentsNotFoundUntil = nextAt
      }
    } else {
      if (entry.tasksController === controller) entry.tasksController = null
      entry.tasksInFlight = false
      if (abortedForPriority) {
        entry.tasksNextAt = Date.now()
      } else if (notFound) {
        entry.tasksNextAt = Date.now() + NOT_FOUND_BACKOFF_MS
      } else {
        const hasRunningProcesses = (backgroundActivityMap[conversationId]?.runningProcesses ?? 0) > 0
        const interval = hasRunningProcesses
          ? TASKS_POLL_ACTIVE_INTERVAL_MS
          : TASKS_POLL_IDLE_INTERVAL_MS
        entry.tasksNextAt = Date.now() + interval
      }
    }
    if (pollEntries.size > 0 && !isDocumentHidden() && !isPausedForConversationLoad()) {
      pumpQueue()
    } else {
      scheduleNextTick()
    }
  }
}

function pumpQueue(): void {
  if (pollEntries.size === 0 || isDocumentHidden() || isPausedForConversationLoad()) {
    clearScheduleTimer()
    return
  }
  const now = Date.now()
  while (inFlightCount < MAX_CONCURRENT_REQUESTS) {
    const task = findNextDueTask(now)
    if (!task) break
    void runPollTask(task.entry, task.kind)
  }
  scheduleNextTick()
}

function reconcileWatchers(): void {
  if (watchers.size === 0) {
    clearScheduleTimer()
    clearLoadPriorityResumeTimer()
    detachGlobalListeners()
    for (const entry of pollEntries.values()) {
      disposePollEntry(entry)
    }
    pollEntries.clear()
    watchedOrder = []
    lastResumeRefreshAt = Number.NEGATIVE_INFINITY
    return
  }

  const targetClients = new Map<string, ApiClient>()
  const nextOrder: string[] = []

  const pushTarget = (id: string | null, client: ApiClient) => {
    if (!id || targetClients.has(id) || nextOrder.length >= MAX_WATCHED_CONVERSATIONS) return
    targetClients.set(id, client)
    nextOrder.push(id)
  }

  for (const reg of watchers.values()) {
    pushTarget(reg.activeConversationId, reg.client)
  }
  for (const reg of watchers.values()) {
    for (const id of reg.ids) {
      pushTarget(id, reg.client)
      if (nextOrder.length >= MAX_WATCHED_CONVERSATIONS) break
    }
    if (nextOrder.length >= MAX_WATCHED_CONVERSATIONS) break
  }

  watchedOrder = nextOrder

  for (const [id, entry] of pollEntries.entries()) {
    if (!targetClients.has(id)) {
      disposePollEntry(entry)
      pollEntries.delete(id)
    }
  }

  const now = Date.now()
  for (let idx = 0; idx < nextOrder.length; idx += 1) {
    const id = nextOrder[idx]
    const client = targetClients.get(id)!
    const existing = pollEntries.get(id)
    if (existing) {
      existing.client = client
      continue
    }
    const entry: PollEntry = {
      conversationId: id,
      client,
      subagentsNextAt: now + idx * SUBAGENT_INITIAL_STAGGER_MS,
      tasksNextAt: now + TASKS_INITIAL_DELAY_MS + idx * TASKS_INITIAL_STAGGER_MS,
      subagentsNotFoundUntil: 0,
      subagentsInFlight: false,
      tasksInFlight: false,
      subagentsFailures: 0,
      tasksFailures: 0,
      subagentsController: null,
      tasksController: null,
      unsubscribeLiveSubagents: subscribeRunningSubagents(id, () => {
        syncFromLiveSubagentsStore(id)
      }),
    }
    pollEntries.set(id, entry)
  }

  if (pollEntries.size === 0) {
    clearScheduleTimer()
    detachGlobalListeners()
    return
  }

  attachGlobalListeners()
  pumpQueue()
}

function upsertWatcher(
  token: symbol,
  client: ApiClient,
  ids: readonly string[],
  activeConversationId: string | null,
): void {
  watchers.set(token, { client, ids, activeConversationId })
  reconcileWatchers()
}

function unregisterWatcher(token: symbol): void {
  if (!watchers.delete(token)) return
  reconcileWatchers()
}

/**
 * Registers visible conversation IDs in the global ref-counted background
 * activity poller (subagents + background shell tasks). Multiple mounted
 * components watching the same conversations share a single polling schedule.
 */
export function useWatchSessionsBackgroundActivity(
  client: ApiClient | null | undefined,
  conversationIds: readonly string[],
  options?: { activeConversationId?: string | null; enabled?: boolean },
): void {
  const [watcherToken] = useState(() => Symbol('session-bg-watcher'))
  const idsKey = normalizeConversationIds(conversationIds).join('\n')
  const activeId =
    typeof options?.activeConversationId === 'string' && options.activeConversationId.trim()
      ? options.activeConversationId.trim()
      : null
  const enabled = options?.enabled !== false && Boolean(client)

  useEffect(() => {
    if (!enabled || !client || (!idsKey && !activeId)) {
      unregisterWatcher(watcherToken)
      return
    }
    const ids = idsKey ? idsKey.split('\n') : []
    upsertWatcher(watcherToken, client, ids, activeId)
  }, [watcherToken, client, idsKey, activeId, enabled])

  useEffect(() => {
    return () => {
      unregisterWatcher(watcherToken)
    }
  }, [watcherToken])
}
