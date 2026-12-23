import { act, render, screen } from '@testing-library/react'
import type { ITheme, ITerminalOptions } from '@xterm/xterm'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { CompiledTerminal } from '../../src/features/themes/engine'
import { setActiveThemeTerminal } from '../../src/features/themes/runtime/terminal'

type MockTerminalInstance = {
  options: ITerminalOptions
  written: string[]
  viewportY: number
  loadAddon: ReturnType<typeof vi.fn>
  open: ReturnType<typeof vi.fn>
  write: ReturnType<typeof vi.fn>
  reset: ReturnType<typeof vi.fn>
  dispose: ReturnType<typeof vi.fn>
}

const terminalInstances: MockTerminalInstance[] = []

vi.mock('@xterm/xterm', () => {
  class MockTerminal {
    options: ITerminalOptions
    written: string[] = []
    viewportY = 42
    loadAddon = vi.fn()
    open = vi.fn()
    write = vi.fn((text: string) => {
      this.written.push(text)
    })
    reset = vi.fn(() => {
      this.written = []
      this.viewportY = 0
    })
    dispose = vi.fn()

    constructor(opts: ITerminalOptions = {}) {
      this.options = { ...opts }
      terminalInstances.push(this)
    }
  }
  return { Terminal: MockTerminal }
})

vi.mock('@xterm/addon-fit', () => {
  class MockFitAddon {
    fit = vi.fn()
  }
  return { FitAddon: MockFitAddon }
})

import { AnsiTerminalView } from '../../src/features/conversations/AnsiTerminalView'

const THEME_A: CompiledTerminal = {
  background: '#1b1030',
  foreground: '#fff3fb',
  cursor: '#ff5fa8',
  ansi: [
    '#140b24',
    '#ff4d6d',
    '#3ddc97',
    '#ffd166',
    '#4ea8de',
    '#ff5fa8',
    '#38e4ae',
    '#f6e8f2',
    '#523d75',
    '#ff758f',
    '#6ff0b8',
    '#ffe08a',
    '#7bc2ee',
    '#ff8cc2',
    '#74f0ca',
    '#ffffff',
  ],
}

const THEME_B: CompiledTerminal = {
  background: '#fff4fa',
  foreground: '#2b1238',
  cursor: '#e0307f',
  ansi: [
    '#2b1238',
    '#c9184a',
    '#15803d',
    '#b45309',
    '#1d4ed8',
    '#e0307f',
    '#0e7490',
    '#e5d8e2',
    '#6b4f78',
    '#e11d48',
    '#16a34a',
    '#d97706',
    '#2563eb',
    '#ec4899',
    '#0891b2',
    '#ffffff',
  ],
}

function expectedXtermTheme(t: CompiledTerminal): ITheme {
  return {
    background: t.background,
    foreground: t.foreground,
    cursor: t.cursor,
    black: t.ansi[0],
    red: t.ansi[1],
    green: t.ansi[2],
    yellow: t.ansi[3],
    blue: t.ansi[4],
    magenta: t.ansi[5],
    cyan: t.ansi[6],
    white: t.ansi[7],
    brightBlack: t.ansi[8],
    brightRed: t.ansi[9],
    brightGreen: t.ansi[10],
    brightYellow: t.ansi[11],
    brightBlue: t.ansi[12],
    brightMagenta: t.ansi[13],
    brightCyan: t.ansi[14],
    brightWhite: t.ansi[15],
  }
}

describe('AnsiTerminalView custom theme integration', () => {
  let getContextSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    terminalInstances.length = 0
    setActiveThemeTerminal(null)
    getContextSpy = vi
      .spyOn(HTMLCanvasElement.prototype, 'getContext')
      .mockReturnValue({} as CanvasRenderingContext2D)
  })

  afterEach(() => {
    setActiveThemeTerminal(null)
    getContextSpy.mockRestore()
  })

  it('mounts with built-in colors when no custom theme is active', () => {
    render(<AnsiTerminalView output="hello world\n" testId="term-default" />)

    expect(terminalInstances).toHaveLength(1)
    expect(terminalInstances[0].options.theme).toBeUndefined()
    const host = screen.getByTestId('term-default')
    expect(host.style.backgroundColor).toBe('')
    expect(host.style.color).toBe('')
  })

  it('applies custom theme on creation and swaps live via options.theme without recreating terminal or losing output/scroll', () => {
    setActiveThemeTerminal(THEME_A)

    const { rerender } = render(<AnsiTerminalView output={'line 1\nline 2\n'} testId="term-live" />)

    expect(terminalInstances).toHaveLength(1)
    const term = terminalInstances[0]
    expect(term.options.theme).toEqual(expectedXtermTheme(THEME_A))
    expect(term.written).toEqual(['line 1\nline 2\n'])

    // Simulate user scroll position in the terminal buffer
    term.viewportY = 17

    act(() => {
      setActiveThemeTerminal(THEME_B)
    })

    // Same Terminal instance, never disposed, never reset, scroll intact
    expect(terminalInstances).toHaveLength(1)
    expect(term.dispose).not.toHaveBeenCalled()
    expect(term.reset).not.toHaveBeenCalled()
    expect(term.written).toEqual(['line 1\nline 2\n'])
    expect(term.viewportY).toBe(17)
    expect(term.options.theme).toEqual(expectedXtermTheme(THEME_B))

    // Appending more output after a live theme swap writes only the delta
    rerender(<AnsiTerminalView output={'line 1\nline 2\nline 3\n'} testId="term-live" />)
    expect(term.written).toEqual(['line 1\nline 2\n', 'line 3\n'])

    // Revert to default built-in colors (null) without recreating terminal
    act(() => {
      setActiveThemeTerminal(null)
    })

    expect(terminalInstances).toHaveLength(1)
    expect(term.dispose).not.toHaveBeenCalled()
    expect(term.reset).not.toHaveBeenCalled()
    expect(term.written).toEqual(['line 1\nline 2\n', 'line 3\n'])
    expect(term.viewportY).toBe(17)
    expect(term.options.theme).toEqual({})

    const host = screen.getByTestId('term-live')
    expect(host.style.backgroundColor).toBe('')
    expect(host.style.color).toBe('')
  })

  it('applies theme background and foreground in fallback <pre> mode and reverts cleanly', () => {
    getContextSpy.mockReturnValue(null)
    setActiveThemeTerminal(THEME_A)

    render(<AnsiTerminalView output={'\x1b[32mOK\x1b[0m done'} testId="term-fb" />)

    const pre = screen.getByTestId('term-fb-fallback')
    expect(pre).toHaveTextContent('OK done')
    expect(pre.style.backgroundColor).toBe('rgb(27, 16, 48)')
    expect(pre.style.color).toBe('rgb(255, 243, 251)')

    act(() => {
      setActiveThemeTerminal(THEME_B)
    })
    expect(pre.style.backgroundColor).toBe('rgb(255, 244, 250)')
    expect(pre.style.color).toBe('rgb(43, 18, 56)')

    act(() => {
      setActiveThemeTerminal(null)
    })
    expect(pre.style.backgroundColor).toBe('')
    expect(pre.style.color).toBe('')
  })
})
