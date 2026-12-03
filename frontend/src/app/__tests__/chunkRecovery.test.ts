import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  CHUNK_RELOAD_WINDOW_MS,
  installChunkRecovery,
  resetChunkRecoveryMemoryForTests,
} from '../chunkRecovery'

function createMemoryStorage() {
  const data = new Map<string, string>()
  return {
    getItem: (key: string) => data.get(key) ?? null,
    setItem: (key: string, value: string) => {
      data.set(key, value)
    },
  }
}

describe('installChunkRecovery (R-14 / B-04)', () => {
  afterEach(() => {
    resetChunkRecoveryMemoryForTests()
    vi.restoreAllMocks()
  })

  it('chama preventDefault sincronamente, recarrega 1 vez quando sonda / retorna ok e evita loop dentro de 10 minutos', async () => {
    let currentTime = 1_000_000
    const storage = createMemoryStorage()
    const probe = vi.fn(async () => true)
    const reload = vi.fn()

    const uninstall = installChunkRecovery({
      buildId: 'build-1',
      storage,
      probe,
      reload,
      now: () => currentTime,
    })

    const firstEvent = new Event('vite:preloadError', { cancelable: true })
    window.dispatchEvent(firstEvent)
    // B-04: preventDefault precisa ocorrer sincronamente durante dispatchEvent para o Vite não lançar erro antes do probe
    expect(firstEvent.defaultPrevented).toBe(true)

    await vi.waitFor(() => {
      expect(reload).toHaveBeenCalledTimes(1)
    })
    expect(probe).toHaveBeenCalledTimes(1)

    // 2º disparo dentro da janela de 10 min não recarrega nem previne default (cai no ErrorBoundary)
    currentTime += CHUNK_RELOAD_WINDOW_MS - 1000
    const secondEvent = new Event('vite:preloadError', { cancelable: true })
    window.dispatchEvent(secondEvent)
    expect(secondEvent.defaultPrevented).toBe(false)
    await Promise.resolve()
    await Promise.resolve()
    expect(reload).toHaveBeenCalledTimes(1)
    expect(probe).toHaveBeenCalledTimes(1)

    // Após 10 min, permite nova recuperação
    currentTime += 2000
    const thirdEvent = new Event('vite:preloadError', { cancelable: true })
    window.dispatchEvent(thirdEvent)
    expect(thirdEvent.defaultPrevented).toBe(true)
    await vi.waitFor(() => {
      expect(reload).toHaveBeenCalledTimes(2)
    })

    uninstall()
  })

  it('não recarrega nem grava cooldown quando a sonda falha', async () => {
    const storage = createMemoryStorage()
    const probe = vi.fn(async () => false)
    const reload = vi.fn()

    const uninstall = installChunkRecovery({
      buildId: 'build-2',
      storage,
      probe,
      reload,
      now: () => 500_000,
    })

    const event = new Event('vite:preloadError', { cancelable: true })
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
    await vi.waitFor(() => {
      expect(probe).toHaveBeenCalledTimes(1)
    })
    expect(reload).not.toHaveBeenCalled()
    expect(storage.getItem('orin:chunk-recovery:build-2')).toBeNull()

    uninstall()
  })

  it('falha fechado sem recarregar quando não há sessionStorage ou quando setItem/getItem lança erro (B-04)', async () => {
    const probeNull = vi.fn(async () => true)
    const reloadNull = vi.fn()
    const uninstallNull = installChunkRecovery({
      buildId: 'build-null-storage',
      storage: null,
      probe: probeNull,
      reload: reloadNull,
      now: () => 1_000_000,
    })

    const evNull = new Event('vite:preloadError', { cancelable: true })
    window.dispatchEvent(evNull)
    expect(evNull.defaultPrevented).toBe(false)
    await Promise.resolve()
    expect(probeNull).not.toHaveBeenCalled()
    expect(reloadNull).not.toHaveBeenCalled()
    uninstallNull()

    // setItem lança QuotaExceededError -> não recarrega nem entra em loop em múltiplos eventos
    const reloadQuota = vi.fn()
    const probeQuota = vi.fn(async () => true)
    const uninstallQuota = installChunkRecovery({
      buildId: 'build-quota',
      storage: {
        getItem: () => null,
        setItem: () => {
          throw new DOMException('QuotaExceededError')
        },
      },
      probe: probeQuota,
      reload: reloadQuota,
      now: () => 1_000_000,
    })

    for (let i = 0; i < 5; i += 1) {
      window.dispatchEvent(new Event('vite:preloadError', { cancelable: true }))
      await Promise.resolve()
      await Promise.resolve()
    }
    expect(reloadQuota).not.toHaveBeenCalled()
    expect(probeQuota).toHaveBeenCalledTimes(1)
    uninstallQuota()

    // getItem lança SecurityError -> falha fechado imediatamente
    const reloadSec = vi.fn()
    const uninstallSec = installChunkRecovery({
      buildId: 'build-sec',
      storage: {
        getItem: () => {
          throw new DOMException('SecurityError')
        },
        setItem: () => undefined,
      },
      probe: async () => true,
      reload: reloadSec,
      now: () => 1_000_000,
    })
    const evSec = new Event('vite:preloadError', { cancelable: true })
    window.dispatchEvent(evSec)
    expect(evSec.defaultPrevented).toBe(false)
    await Promise.resolve()
    expect(reloadSec).not.toHaveBeenCalled()
    uninstallSec()
  })

  it('mantém limite de 1 reload por build em memória mesmo se sessionStorage for limpo (B-04)', async () => {
    const reload = vi.fn()
    const storage1 = createMemoryStorage()
    const uninstall1 = installChunkRecovery({
      buildId: 'build-mem',
      storage: storage1,
      probe: async () => true,
      reload,
      now: () => 2_000_000,
    })

    window.dispatchEvent(new Event('vite:preloadError', { cancelable: true }))
    await vi.waitFor(() => {
      expect(reload).toHaveBeenCalledTimes(1)
    })
    uninstall1()

    // Novo storage vazio para o mesmo buildId dentro dos 10 min continua bloqueado pelo fallback em memória
    const storage2 = createMemoryStorage()
    const uninstall2 = installChunkRecovery({
      buildId: 'build-mem',
      storage: storage2,
      probe: async () => true,
      reload,
      now: () => 2_000_000 + 5_000,
    })

    const secondEvent = new Event('vite:preloadError', { cancelable: true })
    window.dispatchEvent(secondEvent)
    expect(secondEvent.defaultPrevented).toBe(false)
    await Promise.resolve()
    expect(reload).toHaveBeenCalledTimes(1)
    uninstall2()
  })
})
