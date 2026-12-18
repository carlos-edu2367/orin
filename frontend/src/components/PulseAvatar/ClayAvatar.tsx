import { useEffect, useRef, useState, type CSSProperties, type JSX } from 'react'
import { getClayCharacter } from './clay/characters'
import { moodForSemanticState } from './clay/rig'
import { loadClayStage, type ClayInstance } from './clay/stage'
import type { PlushPreset, PulseSemanticState } from './types'
import './clayAvatar.css'

export type ClayAvatarProps = {
  preset: PlushPreset
  state: PulseSemanticState
  size: number
  audioLevel?: number
  reducedMotion?: boolean
  /** Eyes and body follow the mouse; on by default for avatars of 56px and up. */
  followPointer?: boolean
}

type ClayStatus = 'loading' | 'ready' | 'unsupported'

function cssHex(value: number): string {
  return `#${value.toString(16).padStart(6, '0')}`
}

/** Live 3D clay character drawn by the shared WebGL stage (see `clay/stage.ts`). */
export function ClayAvatar({
  preset,
  state,
  size,
  audioLevel = 0,
  reducedMotion = false,
  followPointer,
}: ClayAvatarProps): JSX.Element {
  const canvasRef = useRef<HTMLCanvasElement | null>(null)
  const instanceRef = useRef<ClayInstance | null>(null)
  const [status, setStatus] = useState<ClayStatus>('loading')
  const mood = moodForSemanticState(state)
  const animated = !reducedMotion
  const follow = followPointer ?? size >= 56
  const latest = useRef({ preset, size, mood, animated, followPointer: follow })

  // The stage loads asynchronously; mount with whatever the latest props are by then.
  useEffect(() => {
    latest.current = { preset, size, mood, animated, followPointer: follow }
  }, [preset, size, mood, animated, follow])

  useEffect(() => {
    let cancelled = false
    void loadClayStage().then((stage) => {
      const canvas = canvasRef.current
      if (cancelled || !canvas) return
      if (!stage) {
        setStatus('unsupported')
        return
      }
      try {
        instanceRef.current = stage.mount(canvas, latest.current)
        setStatus('ready')
      } catch {
        setStatus('unsupported')
      }
    })
    return () => {
      cancelled = true
      instanceRef.current?.dispose()
      instanceRef.current = null
    }
  }, [])

  useEffect(() => {
    instanceRef.current?.update({ preset, size, mood, animated, followPointer: follow })
  }, [preset, size, mood, animated, follow, status])

  useEffect(() => {
    instanceRef.current?.setAudioLevel(audioLevel)
  }, [audioLevel, status])

  const spec = getClayCharacter(preset)
  const style = {
    ['--clay-top' as string]: cssHex(spec.colors.top),
    ['--clay-bottom' as string]: cssHex(spec.colors.bottom),
  } as CSSProperties

  return (
    <span
      className="pulse-clay"
      style={style}
      data-pulse-renderer="clay3d"
      data-pulse-clay-status={status}
      data-pulse-clay-mood={mood}
    >
      {status !== 'ready' ? <span className="pulse-clay__fallback" aria-hidden="true" /> : null}
      <canvas
        ref={canvasRef}
        className="pulse-clay__canvas"
        aria-hidden="true"
        onPointerDown={size >= 56 ? () => instanceRef.current?.poke() : undefined}
      />
    </span>
  )
}
