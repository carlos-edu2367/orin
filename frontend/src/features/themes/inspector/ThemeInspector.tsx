import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { useI18n } from '../../../i18n'
import {
  collectVisibleInspectableTargets,
  isInsideThemeEditor,
  isInsideThemeInspector,
  resolvePartForElement,
  type ResolvedPartTarget,
} from './resolvePart'
import './themeInspector.css'

export interface ThemeInspectorProps {
  active: boolean
  onPick: (part: string) => void
  onCancel: () => void
}

interface HighlightBox {
  readonly left: number
  readonly top: number
  readonly width: number
  readonly height: number
}

const BLOCKED_POINTER_EVENTS = [
  'pointerdown',
  'pointerup',
  'mousedown',
  'mouseup',
  'auxclick',
  'dblclick',
  'contextmenu',
  'touchstart',
] as const

function readBox(el: HTMLElement): HighlightBox | null {
  const rect = el.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return null
  return {
    left: Math.round(rect.left),
    top: Math.round(rect.top),
    width: Math.round(rect.width),
    height: Math.round(rect.height),
  }
}

function computeLabelPosition(box: HighlightBox): { left: number; top: number } {
  const vw = typeof window !== 'undefined' ? window.innerWidth : 1280
  const vh = typeof window !== 'undefined' ? window.innerHeight : 800
  const labelHeight = 30
  const margin = 8
  const preferAbove = box.top >= labelHeight + margin + 52
  const top = preferAbove
    ? Math.max(margin, box.top - labelHeight - 6)
    : Math.min(vh - labelHeight - margin, box.top + box.height + 6)
  const left = Math.max(margin, Math.min(box.left, vw - 220))
  return { left, top }
}

export function ThemeInspector({ active, onPick, onCancel }: ThemeInspectorProps) {
  const { t } = useI18n()
  const [target, setTarget] = useState<ResolvedPartTarget | null>(null)
  const [box, setBox] = useState<HighlightBox | null>(null)

  const onPickRef = useRef(onPick)
  const onCancelRef = useRef(onCancel)
  const targetRef = useRef<ResolvedPartTarget | null>(null)

  useEffect(() => {
    onPickRef.current = onPick
    onCancelRef.current = onCancel
  }, [onPick, onCancel])

  const selectTarget = useCallback((next: ResolvedPartTarget | null) => {
    targetRef.current = next
    setTarget(next)
    setBox(next ? readBox(next.element) : null)
  }, [])

  useEffect(() => {
    if (!active) {
      document.documentElement.removeAttribute('data-theme-inspector-active')
      return
    }

    document.documentElement.setAttribute('data-theme-inspector-active', 'true')

    const syncBox = () => {
      const current = targetRef.current
      if (!current || !current.element.isConnected) {
        selectTarget(null)
        return
      }
      setBox(readBox(current.element))
    }

    const resolveFromPointerEvent = (event: MouseEvent | PointerEvent): ResolvedPartTarget | null => {
      const directTarget = event.target instanceof Element ? event.target : null
      if (directTarget && (isInsideThemeEditor(directTarget) || isInsideThemeInspector(directTarget))) {
        return null
      }
      const atPoint = typeof document.elementFromPoint === 'function'
        ? document.elementFromPoint(event.clientX, event.clientY)
        : null
      const candidate = atPoint && atPoint !== document.documentElement && atPoint !== document.body
        ? atPoint
        : directTarget
      return resolvePartForElement(candidate)
    }

    const handlePointerMove = (event: PointerEvent | MouseEvent) => {
      const resolved = resolveFromPointerEvent(event)
      if (!resolved) {
        if (targetRef.current !== null) {
          selectTarget(null)
        }
        return
      }
      if (
        targetRef.current?.element !== resolved.element
        || targetRef.current?.part !== resolved.part
      ) {
        selectTarget(resolved)
      }
    }

    const shouldAllowEvent = (eventTarget: EventTarget | null): boolean => {
      return isInsideThemeEditor(eventTarget) || isInsideThemeInspector(eventTarget)
    }

    const handleBlockedPointer = (event: Event) => {
      if (shouldAllowEvent(event.target)) return
      event.preventDefault()
      event.stopPropagation()
      event.stopImmediatePropagation()
    }

    const handleClickCapture = (event: MouseEvent) => {
      if (shouldAllowEvent(event.target)) return
      event.preventDefault()
      event.stopPropagation()
      event.stopImmediatePropagation()

      const resolved = resolveFromPointerEvent(event) ?? resolvePartForElement(event.target)
      if (resolved) {
        selectTarget(null)
        onPickRef.current(resolved.part)
      }
    }

    const handleKeyDownCapture = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        selectTarget(null)
        onCancelRef.current()
        return
      }

      const isForward = event.key === 'ArrowDown'
        || event.key === 'ArrowRight'
        || (event.key === 'Tab' && !event.shiftKey)
      const isBackward = event.key === 'ArrowUp'
        || event.key === 'ArrowLeft'
        || (event.key === 'Tab' && event.shiftKey)

      if (isForward || isBackward) {
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        const targets = collectVisibleInspectableTargets(document)
        if (targets.length === 0) {
          selectTarget(null)
          return
        }
        const currentEl = targetRef.current?.element ?? null
        const currentIdx = currentEl ? targets.findIndex((item) => item.element === currentEl) : -1
        let nextIdx: number
        if (currentIdx === -1) {
          nextIdx = isForward ? 0 : targets.length - 1
        } else {
          const step = isForward ? 1 : -1
          nextIdx = (currentIdx + step + targets.length) % targets.length
        }
        const nextTarget = targets[nextIdx]
        if (typeof nextTarget.element.scrollIntoView === 'function') {
          nextTarget.element.scrollIntoView({ block: 'nearest', inline: 'nearest' })
        }
        selectTarget(nextTarget)
        return
      }

      if (event.key === 'Enter' || event.key === ' ' || event.code === 'Space') {
        if (shouldAllowEvent(event.target) && !targetRef.current) return
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        if (targetRef.current) {
          const picked = targetRef.current.part
          selectTarget(null)
          onPickRef.current(picked)
        }
        return
      }

      // Block unmodified text/activation keys on programmatically focused app elements outside the editor.
      if (!shouldAllowEvent(event.target) && !event.ctrlKey && !event.metaKey && !event.altKey) {
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
      }
    }

    const handleKeyUpCapture = (event: KeyboardEvent) => {
      if (
        (event.key === 'Enter' || event.key === ' ' || event.code === 'Space')
        && !shouldAllowEvent(event.target)
      ) {
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
      }
    }

    window.addEventListener('pointermove', handlePointerMove, true)
    window.addEventListener('mousemove', handlePointerMove, true)
    for (const type of BLOCKED_POINTER_EVENTS) {
      window.addEventListener(type, handleBlockedPointer, true)
    }
    window.addEventListener('click', handleClickCapture, true)
    window.addEventListener('keydown', handleKeyDownCapture, true)
    window.addEventListener('keyup', handleKeyUpCapture, true)
    window.addEventListener('scroll', syncBox, true)
    window.addEventListener('resize', syncBox, true)

    return () => {
      window.removeEventListener('pointermove', handlePointerMove, true)
      window.removeEventListener('mousemove', handlePointerMove, true)
      for (const type of BLOCKED_POINTER_EVENTS) {
        window.removeEventListener(type, handleBlockedPointer, true)
      }
      window.removeEventListener('click', handleClickCapture, true)
      window.removeEventListener('keydown', handleKeyDownCapture, true)
      window.removeEventListener('keyup', handleKeyUpCapture, true)
      window.removeEventListener('scroll', syncBox, true)
      window.removeEventListener('resize', syncBox, true)
      document.documentElement.removeAttribute('data-theme-inspector-active')
      selectTarget(null)
    }
  }, [active, selectTarget])

  if (!active || typeof document === 'undefined') {
    return null
  }

  const partLabel = target ? t(`themeImages.inspector.parts.${target.part}`) : null
  const labelPos = box ? computeLabelPosition(box) : null

  return createPortal(
    <div className="theme-inspector-root" data-theme-inspector="true" data-testid="theme-inspector">
      <div className="theme-inspector__banner" role="status" aria-live="polite">
        <p className="theme-inspector__banner-text">
          {partLabel
            ? `${t('themeImages.inspector.labelPrefix')}: ${partLabel}`
            : t('themeImages.inspector.banner')}
        </p>
        <button
          type="button"
          className="ghost-button theme-inspector__cancel"
          data-theme-inspector-cancel="true"
          data-testid="theme-inspector-cancel"
          onClick={() => {
            selectTarget(null)
            onCancel()
          }}
        >
          {t('themeImages.inspector.cancel')}
        </button>
      </div>

      {box && partLabel && labelPos ? (
        <>
          <div
            className="theme-inspector__highlight"
            data-testid="theme-inspector-highlight"
            aria-hidden="true"
            style={{
              left: `${box.left}px`,
              top: `${box.top}px`,
              width: `${box.width}px`,
              height: `${box.height}px`,
            }}
          />
          <div
            className="theme-inspector__label"
            data-testid="theme-inspector-label"
            aria-hidden="true"
            style={{
              left: `${labelPos.left}px`,
              top: `${labelPos.top}px`,
            }}
          >
            {partLabel}
          </div>
        </>
      ) : null}
    </div>,
    document.body,
  )
}
