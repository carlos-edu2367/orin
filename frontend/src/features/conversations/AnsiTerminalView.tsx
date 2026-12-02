import React, { useEffect, useMemo, useRef, useState } from 'react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'

export interface AnsiTerminalViewProps {
  output?: string
  chunks?: readonly string[]
  testId?: string
}

const ANSI_STRIP_RE = new RegExp(
  `${String.fromCharCode(0x1b)}\\[[0-9;?]*[ -/]*[@-~]|${String.fromCharCode(0x1b)}\\][^${String.fromCharCode(0x07)}]*(?:${String.fromCharCode(0x07)}|${String.fromCharCode(0x1b)}\\\\)`,
  'g',
)

function stripAnsiForFallback(text: string): string {
  return text.replace(ANSI_STRIP_RE, '')
}

function canMountXterm(): boolean {
  if (typeof window === 'undefined' || typeof document === 'undefined') return false
  try {
    const canvas = document.createElement('canvas')
    return Boolean(canvas && typeof canvas.getContext === 'function' && canvas.getContext('2d'))
  } catch {
    return false
  }
}

export const AnsiTerminalView: React.FC<AnsiTerminalViewProps> = ({
  output,
  chunks,
  testId = 'ansi-terminal-view',
}) => {
  const containerRef = useRef<HTMLDivElement | null>(null)
  const termRef = useRef<Terminal | null>(null)
  const writtenLenRef = useRef<number>(0)
  const [fallbackMode, setFallbackMode] = useState<boolean>(() => !canMountXterm())

  const fullText = useMemo(() => {
    if (chunks && chunks.length > 0) {
      return chunks.join('')
    }
    return output ?? ''
  }, [chunks, output])

  useEffect(() => {
    if (fallbackMode) return
    const host = containerRef.current
    if (!host) return

    let terminal: Terminal | null = null
    let fitAddon: FitAddon | null = null
    try {
      terminal = new Terminal({
        disableStdin: true,
        convertEol: true,
        cursorBlink: false,
        scrollback: 5000,
        fontSize: 12,
        fontFamily: 'var(--font-mono, ui-monospace, SFMono-Regular, Menlo, monospace)',
      })
      fitAddon = new FitAddon()
      terminal.loadAddon(fitAddon)
      terminal.open(host)
      try {
        fitAddon.fit()
      } catch {
        // Container may not have measured geometry yet
      }
      termRef.current = terminal
      writtenLenRef.current = 0
      if (fullText) {
        terminal.write(fullText)
        writtenLenRef.current = fullText.length
      }
    } catch {
      queueMicrotask(() => setFallbackMode(true))
      return
    }

    const onResize = () => {
      try {
        fitAddon?.fit()
      } catch {
        // Ignore transient resize failures
      }
    }
    window.addEventListener('resize', onResize)

    return () => {
      window.removeEventListener('resize', onResize)
      termRef.current = null
      writtenLenRef.current = 0
      try {
        terminal?.dispose()
      } catch {
        // Ignore teardown errors
      }
    }
    // Mount once when xterm mode is active; incremental writes happen in the effect below
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fallbackMode])

  useEffect(() => {
    if (fallbackMode) return
    const terminal = termRef.current
    if (!terminal) return
    if (fullText.length < writtenLenRef.current) {
      terminal.reset()
      writtenLenRef.current = 0
    }
    if (fullText.length > writtenLenRef.current) {
      const delta = fullText.slice(writtenLenRef.current)
      terminal.write(delta)
      writtenLenRef.current = fullText.length
    }
  }, [fallbackMode, fullText])

  if (fallbackMode) {
    const plain = stripAnsiForFallback(fullText)
    return (
      <pre
        data-testid={`${testId}-fallback`}
        className="code-workbench__terminal-output max-h-72 overflow-auto whitespace-pre-wrap break-words rounded-md bg-[var(--surface-raised)] p-2 font-mono text-xs text-[var(--text-primary)]"
      >
        {plain}
      </pre>
    )
  }

  return (
    <div
      ref={containerRef}
      data-testid={testId}
      className="code-workbench__terminal-output max-h-72 min-h-20 overflow-hidden rounded-md border border-[var(--border-subtle)] bg-[var(--surface-raised)] p-1 text-xs text-[var(--text-primary)]"
    />
  )
}
