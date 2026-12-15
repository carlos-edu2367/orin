import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import type { ApiClient } from '../../api/client'
import { listPulses, type PulseInstance } from '../../api/pulses'
import { PULSE_UPDATED_EVENT } from './pulseNavigation'

const PULSE_REFRESH_DEBOUNCE_MS = 250

export type PulseLiveContextValue = {
  pulses: PulseInstance[]
  primaryPulse: PulseInstance | null
  totalPendingCount: number
  loading: boolean
  hasLoaded?: boolean
  refreshPulses: () => Promise<void>
  upsertPulseLocal: (pulse: PulseInstance) => void
  removePulseLocal: (pulseId: string) => void
}

const DEFAULT_PULSE_LIVE_CONTEXT: PulseLiveContextValue = {
  pulses: [],
  primaryPulse: null,
  totalPendingCount: 0,
  loading: false,
  hasLoaded: true,
  refreshPulses: async () => undefined,
  upsertPulseLocal: () => undefined,
  removePulseLocal: () => undefined,
}

export const PulseLiveContext = createContext<PulseLiveContextValue>(
  DEFAULT_PULSE_LIVE_CONTEXT,
)

export type PulseLiveProviderProps = {
  client?: ApiClient | null
  children: ReactNode
}

export function PulseLiveProvider({ client, children }: PulseLiveProviderProps) {
  const [pulses, setPulses] = useState<PulseInstance[]>([])
  const [loading, setLoading] = useState<boolean>(false)
  const [hasLoaded, setHasLoaded] = useState<boolean>(!client)
  const mountedRef = useRef<boolean>(true)
  const abortRef = useRef<AbortController | null>(null)
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null)

  const refreshPulses = useCallback(async () => {
    if (!client) {
      if (mountedRef.current) {
        setHasLoaded(true)
      }
      return
    }
    abortRef.current?.abort()
    const controller = new AbortController()
    abortRef.current = controller

    if (mountedRef.current) {
      setLoading(true)
    }

    try {
      const response = await listPulses(client, { signal: controller.signal })
      if (!mountedRef.current || controller.signal.aborted) return
      setPulses(response.items)
    } catch {
      // Fail-open silently when pulses endpoint is unavailable or request was aborted
    } finally {
      if (mountedRef.current && abortRef.current === controller) {
        setLoading(false)
        setHasLoaded(true)
      }
    }
  }, [client])

  useEffect(() => {
    mountedRef.current = true
    let cancelled = false
    if (client) {
      void Promise.resolve().then(() => {
        if (!cancelled && mountedRef.current) {
          void refreshPulses()
        }
      })
    }
    return () => {
      cancelled = true
      mountedRef.current = false
      abortRef.current?.abort()
      if (debounceTimerRef.current !== null) {
        clearTimeout(debounceTimerRef.current)
        debounceTimerRef.current = null
      }
    }
  }, [client, refreshPulses])

  useEffect(() => {
    if (!client || typeof window === 'undefined') return

    const handlePulseUpdated = () => {
      if (debounceTimerRef.current !== null) {
        clearTimeout(debounceTimerRef.current)
      }
      debounceTimerRef.current = setTimeout(() => {
        debounceTimerRef.current = null
        void refreshPulses()
      }, PULSE_REFRESH_DEBOUNCE_MS)
    }

    const handleVisibilityChange = () => {
      if (typeof document !== 'undefined' && document.visibilityState === 'visible') {
        void refreshPulses()
      }
    }

    window.addEventListener(PULSE_UPDATED_EVENT, handlePulseUpdated)
    if (typeof document !== 'undefined') {
      document.addEventListener('visibilitychange', handleVisibilityChange)
    }

    return () => {
      window.removeEventListener(PULSE_UPDATED_EVENT, handlePulseUpdated)
      if (typeof document !== 'undefined') {
        document.removeEventListener('visibilitychange', handleVisibilityChange)
      }
      if (debounceTimerRef.current !== null) {
        clearTimeout(debounceTimerRef.current)
        debounceTimerRef.current = null
      }
    }
  }, [client, refreshPulses])

  const upsertPulseLocal = useCallback((pulse: PulseInstance) => {
    setPulses((prev) => {
      const idx = prev.findIndex((item) => item.pulse_id === pulse.pulse_id)
      if (idx >= 0) {
        const next = prev.slice()
        next[idx] = pulse
        return next
      }
      return pulse.is_primary ? [pulse, ...prev] : [...prev, pulse]
    })
  }, [])

  const removePulseLocal = useCallback((pulseId: string) => {
    setPulses((prev) => prev.filter((item) => item.pulse_id !== pulseId))
  }, [])

  const primaryPulse = useMemo<PulseInstance | null>(
    () => pulses.find((item) => item.is_primary) ?? pulses[0] ?? null,
    [pulses],
  )

  const totalPendingCount = useMemo<number>(
    () => pulses.reduce((sum, item) => sum + (item.pending_initiatives_count || 0), 0),
    [pulses],
  )

  const value = useMemo<PulseLiveContextValue>(
    () => ({
      pulses,
      primaryPulse,
      totalPendingCount,
      loading,
      hasLoaded,
      refreshPulses,
      upsertPulseLocal,
      removePulseLocal,
    }),
    [
      pulses,
      primaryPulse,
      totalPendingCount,
      loading,
      hasLoaded,
      refreshPulses,
      upsertPulseLocal,
      removePulseLocal,
    ],
  )

  return (
    <PulseLiveContext.Provider value={value}>
      {children}
    </PulseLiveContext.Provider>
  )
}

export function usePulseLive(): PulseLiveContextValue {
  return useContext(PulseLiveContext)
}
