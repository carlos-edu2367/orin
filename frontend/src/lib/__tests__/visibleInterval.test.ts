import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { setVisibleInterval } from '../visibleInterval'

function setVisibility(state: 'visible' | 'hidden') {
  Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => state })
  document.dispatchEvent(new Event('visibilitychange'))
}

describe('setVisibleInterval', () => {
  beforeEach(() => {
    vi.useFakeTimers()
    setVisibility('visible')
  })
  afterEach(() => {
    vi.useRealTimers()
    setVisibility('visible')
  })

  it('dispara a cada intervalo com a aba visível', () => {
    const callback = vi.fn()
    const stop = setVisibleInterval(callback, 1000)
    vi.advanceTimersByTime(3000)
    expect(callback).toHaveBeenCalledTimes(3)
    stop()
  })

  it('não dispara com a aba oculta e atualiza uma vez ao voltar', () => {
    const callback = vi.fn()
    const stop = setVisibleInterval(callback, 1000)
    setVisibility('hidden')
    vi.advanceTimersByTime(60_000)
    expect(callback).not.toHaveBeenCalled()
    setVisibility('visible')
    expect(callback).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(1000)
    expect(callback).toHaveBeenCalledTimes(2)
    stop()
  })

  it('não dispara ao ficar visível se nenhum tick foi pulado', () => {
    const callback = vi.fn()
    const stop = setVisibleInterval(callback, 1000)
    setVisibility('hidden')
    setVisibility('visible')
    expect(callback).not.toHaveBeenCalled()
    stop()
  })

  it('parar remove o intervalo e o listener', () => {
    const callback = vi.fn()
    const stop = setVisibleInterval(callback, 1000)
    setVisibility('hidden')
    vi.advanceTimersByTime(2000)
    stop()
    setVisibility('visible')
    vi.advanceTimersByTime(5000)
    expect(callback).not.toHaveBeenCalled()
  })
})
