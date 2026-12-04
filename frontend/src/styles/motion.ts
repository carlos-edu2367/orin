import type { Transition } from 'motion/react'

export const ORIN_EASE_SNAPPY: [number, number, number, number] = [0.22, 1, 0.36, 1]

export const ORIN_SPRING_SNAPPY: Transition = {
  type: 'spring',
  stiffness: 420,
  damping: 34,
  mass: 0.85,
}

export const ORIN_SPRING_GENTLE: Transition = {
  type: 'spring',
  stiffness: 320,
  damping: 30,
  mass: 0.95,
}

export const ORIN_SPRING_SHEET: Transition = {
  type: 'spring',
  stiffness: 380,
  damping: 32,
  mass: 0.9,
}

export const ORIN_FADE_BLUR: Transition = {
  duration: 0.24,
  ease: ORIN_EASE_SNAPPY,
}

export function motionTransition(transition: Transition, reduceMotion: boolean): Transition {
  return reduceMotion ? { duration: 0 } : transition
}
