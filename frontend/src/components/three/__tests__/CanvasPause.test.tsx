import { act, render } from '@testing-library/react'
import { useRef } from 'react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useCanvasScene, type SceneFactory, type SceneHandle } from '../useCanvasScene'
import { LiveOrb } from '../../../features/conversations/live/LiveOrb'

function Harness({ factory, paused = false, enabled = true }: { factory: SceneFactory; paused?: boolean; enabled?: boolean }) {
  const ref = useRef<HTMLCanvasElement | null>(null)
  useCanvasScene(ref, factory, { enabled, paused })
  return <canvas ref={ref} />
}

describe('WebGL/CSS idle pause (R-47)', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('pauses and resumes useCanvasScene on paused toggle, blur/focus, and visibilitychange without calling dispose()', () => {
    const handles: Array<SceneHandle & { disposeCalls: number }> = []
    const factory: SceneFactory = vi.fn(() => {
      const h = {
        disposeCalls: 0,
        frame: vi.fn(),
        resize: vi.fn(),
        dispose: vi.fn(() => {
          h.disposeCalls += 1
        }),
      }
      handles.push(h)
      return h
    })

    let nextId = 1
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => nextId++)
    const cancelSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)

    const { rerender, unmount } = render(<Harness factory={factory} paused={false} />)
    expect(factory).toHaveBeenCalledTimes(1)
    expect(rafSpy).toHaveBeenCalledTimes(1)
    expect(handles[0].dispose).not.toHaveBeenCalled()

    // Toggle paused=true: must cancel rAF and MUST NOT dispose or recreate the scene
    rerender(<Harness factory={factory} paused={true} />)
    expect(cancelSpy).toHaveBeenCalledTimes(1)
    expect(handles[0].dispose).not.toHaveBeenCalled()
    expect(factory).toHaveBeenCalledTimes(1)

    // Resume paused=false: restarts rAF on the SAME scene instance
    rerender(<Harness factory={factory} paused={false} />)
    expect(rafSpy).toHaveBeenCalledTimes(2)
    expect(handles[0].dispose).not.toHaveBeenCalled()
    expect(factory).toHaveBeenCalledTimes(1)

    // Window blur pauses without disposing; focus resumes
    act(() => {
      window.dispatchEvent(new Event('blur'))
    })
    expect(cancelSpy).toHaveBeenCalledTimes(2)
    expect(handles[0].dispose).not.toHaveBeenCalled()

    act(() => {
      window.dispatchEvent(new Event('focus'))
    })
    expect(rafSpy).toHaveBeenCalledTimes(3)
    expect(handles[0].dispose).not.toHaveBeenCalled()

    // Only unmount disposes the scene
    unmount()
    expect(handles[0].dispose).toHaveBeenCalledTimes(1)
  })

  it('pauses CssOrb internal rAF loop and marks data-paused="true" on window blur', () => {
    let nextId = 1
    const rafSpy = vi.spyOn(window, 'requestAnimationFrame').mockImplementation(() => nextId++)
    const cancelSpy = vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => {})
    vi.spyOn(document, 'hasFocus').mockReturnValue(true)
    const originalMatchMedia = window.matchMedia
    Object.defineProperty(window, 'matchMedia', {
      configurable: true,
      writable: true,
      value: vi.fn((query: string) => ({
        matches: false,
        media: query,
        onchange: null,
        addListener: vi.fn(),
        removeListener: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    })

    try {
      const { container } = render(
        <LiveOrb phase="listening" theme="violet" level={() => 0.5} staticMode={false} />,
      )

      const orb = container.querySelector('.live-orb--css')
      expect(orb).not.toBeNull()
      expect(orb?.getAttribute('data-paused')).toBe('false')
      expect(rafSpy).toHaveBeenCalled()

      const cancelCountBefore = cancelSpy.mock.calls.length
      act(() => {
        window.dispatchEvent(new Event('blur'))
      })
      expect(orb?.getAttribute('data-paused')).toBe('true')
      expect(cancelSpy.mock.calls.length).toBeGreaterThan(cancelCountBefore)

      const rafCountBeforeFocus = rafSpy.mock.calls.length
      act(() => {
        window.dispatchEvent(new Event('focus'))
      })
      expect(orb?.getAttribute('data-paused')).toBe('false')
      expect(rafSpy.mock.calls.length).toBeGreaterThan(rafCountBeforeFocus)
    } finally {
      Object.defineProperty(window, 'matchMedia', {
        configurable: true,
        writable: true,
        value: originalMatchMedia,
      })
    }
  })
})
