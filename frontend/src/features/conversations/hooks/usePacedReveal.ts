import { useEffect, useRef, useState } from 'react'

export type UsePacedRevealOptions = {
  streaming: boolean
  reduceMotion?: boolean
  /** Minimum characters revealed per animation frame when backlog exists. */
  minCharsPerFrame?: number
}

/**
 * Smooths visual text reveal during active streaming (Etapa 3.19 / R-70).
 *
 * - When `streaming` is false, `reduceMotion` is true, or `requestAnimationFrame`
 *   is unavailable (e.g. headless/JSDOM fallback), immediately returns `targetText`.
 * - Starts from the initial `targetText.length` on mount so already-buffered text
 *   (or historical/reconnected messages) never flickers backward, then paces newly
 *   arriving chunks across animation frames.
 */
export function usePacedReveal(
  targetText: string,
  { streaming, reduceMotion = false, minCharsPerFrame = 3 }: UsePacedRevealOptions,
): string {
  const hasRaf = typeof requestAnimationFrame === 'function' && typeof cancelAnimationFrame === 'function'
  const immediate = !streaming || reduceMotion || !hasRaf

  const [revealedLength, setRevealedLength] = useState<number>(() => targetText.length)
  const targetRef = useRef(targetText)
  const revealedRef = useRef(revealedLength)

  useEffect(() => {
    targetRef.current = targetText
  }, [targetText])

  useEffect(() => {
    revealedRef.current = revealedLength
  }, [revealedLength])

  useEffect(() => {
    if (immediate) {
      revealedRef.current = targetText.length
      return
    }

    if (targetText.length <= revealedRef.current) {
      revealedRef.current = targetText.length
      return
    }

    let frameId = 0
    let cancelled = false

    const step = () => {
      if (cancelled) return
      const targetLen = targetRef.current.length
      const current = revealedRef.current
      if (current >= targetLen) {
        revealedRef.current = targetLen
        setRevealedLength(targetLen)
        return
      }
      const backlog = targetLen - current
      const delta = Math.max(minCharsPerFrame, Math.ceil(backlog * 0.25))
      const next = Math.min(targetLen, current + delta)
      revealedRef.current = next
      setRevealedLength(next)
      if (next < targetLen) {
        frameId = requestAnimationFrame(step)
      }
    }

    frameId = requestAnimationFrame(step)
    return () => {
      cancelled = true
      cancelAnimationFrame(frameId)
    }
  }, [immediate, minCharsPerFrame, targetText])

  if (immediate) return targetText
  if (revealedLength >= targetText.length) return targetText
  return targetText.slice(0, Math.max(0, revealedLength))
}
