import { afterEach, describe, expect, it, vi } from 'vitest'
import { copyTextToClipboard, writeTextToClipboard } from '../clipboard'

describe('clipboard utility', () => {
  const originalClipboard = navigator.clipboard
  const originalExecCommand = document.execCommand

  afterEach(() => {
    delete (window as { orinDesktop?: unknown }).orinDesktop
    Object.defineProperty(navigator, 'clipboard', {
      value: originalClipboard,
      configurable: true,
    })
    document.execCommand = originalExecCommand
    vi.restoreAllMocks()
  })

  it('prefers native Electron IPC bridge when available', async () => {
    const writeClipboard = vi.fn(async () => true)
    ;(window as { orinDesktop?: unknown }).orinDesktop = { writeClipboard }
    const browserWrite = vi.fn(async () => undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: browserWrite },
      configurable: true,
    })

    const ok = await copyTextToClipboard('https://demo.trycloudflare.com')
    expect(ok).toBe(true)
    expect(writeClipboard).toHaveBeenCalledWith('https://demo.trycloudflare.com')
    expect(browserWrite).not.toHaveBeenCalled()
  })

  it('falls back to navigator.clipboard when Electron IPC fails or is absent', async () => {
    const writeClipboard = vi.fn(async () => false)
    ;(window as { orinDesktop?: unknown }).orinDesktop = { writeClipboard }
    const browserWrite = vi.fn(async () => undefined)
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: browserWrite },
      configurable: true,
    })

    const ok = await copyTextToClipboard('const x = 42')
    expect(ok).toBe(true)
    expect(writeClipboard).toHaveBeenCalledWith('const x = 42')
    expect(browserWrite).toHaveBeenCalledWith('const x = 42')
  })

  it('falls back to document.execCommand copy when Clipboard API rejects', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: vi.fn(async () => { throw new DOMException('NotAllowedError') }) },
      configurable: true,
    })
    const execSpy = vi.fn(() => true)
    document.execCommand = execSpy

    const ok = await copyTextToClipboard('orin://pair?server=https://a.trycloudflare.com&code=123')
    expect(ok).toBe(true)
    expect(execSpy).toHaveBeenCalledWith('copy')
  })

  it('rejects writeTextToClipboard when every mechanism fails', async () => {
    Object.defineProperty(navigator, 'clipboard', {
      value: undefined,
      configurable: true,
    })
    document.execCommand = vi.fn(() => false)

    await expect(writeTextToClipboard('fail')).rejects.toThrow('Clipboard write failed')
  })
})
