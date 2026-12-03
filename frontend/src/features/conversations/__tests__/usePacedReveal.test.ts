import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { usePacedReveal } from '../hooks/usePacedReveal'

describe('usePacedReveal (R-70)', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('paces newly arriving streaming text across rAF frames and snaps immediately when streaming ends', () => {
    const queue: Array<(time: number) => void> = []
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb) => {
      queue.push(cb)
      return queue.length
    })
    vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})

    const { result, rerender } = renderHook(
      ({ text, streaming }: { text: string; streaming: boolean }) =>
        usePacedReveal(text, { streaming, reduceMotion: false, minCharsPerFrame: 4 }),
      { initialProps: { text: '', streaming: true } },
    )

    expect(result.current).toBe('')

    rerender({ text: 'Hello streaming world from Orin!', streaming: true })
    // Before rAF ticks, text has not jumped all the way yet
    expect(result.current.length).toBeLessThan('Hello streaming world from Orin!'.length)

    act(() => {
      const cb = queue.shift()
      cb?.(16)
    })
    expect(result.current.length).toBeGreaterThan(0)
    expect(result.current.length).toBeLessThan('Hello streaming world from Orin!'.length)

    // Finishing the turn snaps immediately to the full targetText
    rerender({ text: 'Hello streaming world from Orin!', streaming: false })
    expect(result.current).toBe('Hello streaming world from Orin!')
  })

  it('reveals text immediately when reduceMotion is true', () => {
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame')
    const { result, rerender } = renderHook(
      ({ text }: { text: string }) => usePacedReveal(text, { streaming: true, reduceMotion: true }),
      { initialProps: { text: '' } },
    )
    rerender({ text: 'Immediate output without pacing' })
    expect(result.current).toBe('Immediate output without pacing')
    expect(rafSpy).not.toHaveBeenCalled()
  })

  it('falls back deterministically when requestAnimationFrame is unavailable', () => {
    const originalRaf = globalThis.requestAnimationFrame
    // @ts-expect-error simulating headless environment without rAF
    globalThis.requestAnimationFrame = undefined
    try {
      const { result, rerender } = renderHook(
        ({ text }: { text: string }) => usePacedReveal(text, { streaming: true, reduceMotion: false }),
        { initialProps: { text: '' } },
      )
      rerender({ text: 'Headless deterministic output' })
      expect(result.current).toBe('Headless deterministic output')
    } finally {
      globalThis.requestAnimationFrame = originalRaf
    }
  })
})
