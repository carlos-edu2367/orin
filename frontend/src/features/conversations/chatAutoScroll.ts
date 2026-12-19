export type ScrollGuardState = {
  lastScrollTop: number
  lastScrollHeight: number
  userUpUntilMs: number
  draggingScrollbar: boolean
}

export const PIN_NEAR_BOTTOM_THRESHOLD_PX = 120
export const UNPIN_MIN_DISTANCE_PX = 24
export const USER_SCROLL_UP_WINDOW_MS = 650
export const SCROLLBAR_DRAG_WINDOW_MS = 1500
const SCROLLBAR_HIT_WIDTH_PX = 28

export function createScrollGuardState(scrollTop = 0, scrollHeight = 0): ScrollGuardState {
  return {
    lastScrollTop: scrollTop,
    lastScrollHeight: scrollHeight,
    userUpUntilMs: 0,
    draggingScrollbar: false,
  }
}

export function syncScrollGuardMetrics(
  guard: ScrollGuardState,
  element: Pick<HTMLElement, 'scrollTop' | 'scrollHeight'>,
): void {
  guard.lastScrollTop = element.scrollTop
  guard.lastScrollHeight = element.scrollHeight
}

export function clearUserScrollUpIntent(guard: ScrollGuardState): void {
  guard.userUpUntilMs = 0
  guard.draggingScrollbar = false
}

export type ScrollEvaluationResult = {
  nextPinned: boolean
  shouldReanchorToBottom: boolean
}

/**
 * Decides whether a scroll container should stay pinned to the bottom, unpin,
 * or re-anchor after content height changes (streaming, async layout, or
 * `content-visibility: auto` recalc).
 *
 * Content growth never unpins an already-pinned viewport unless the user
 * actively signaled upward scrolling intent.
 */
export function evaluateScrollEvent(
  guard: ScrollGuardState,
  currentlyPinned: boolean,
  metrics: { scrollTop: number; scrollHeight: number; clientHeight: number },
  nowMs: number,
): ScrollEvaluationResult {
  const distFromBottom = metrics.scrollHeight - metrics.scrollTop - metrics.clientHeight
  const nearBottom = distFromBottom < PIN_NEAR_BOTTOM_THRESHOLD_PX
  const prevTop = guard.lastScrollTop
  const prevHeight = guard.lastScrollHeight
  const movingUp = metrics.scrollTop < prevTop - 2
  const heightChanged = Math.abs(metrics.scrollHeight - prevHeight) > 1
  const userUpIntent = guard.draggingScrollbar || nowMs < guard.userUpUntilMs

  guard.lastScrollTop = metrics.scrollTop
  guard.lastScrollHeight = metrics.scrollHeight

  if (currentlyPinned) {
    // Unpin if the user explicitly scrolled up, or if scrollTop moved up on a
    // stable-height viewport (e.g. keyboard/accessibility/synthetic scroll), or
    // if an unmeasured container was explicitly positioned mid-scroll.
    const unmeasuredExplicitMidScroll = prevHeight === 0 && metrics.scrollTop > 0 && !nearBottom
    const shouldUnpin =
      (userUpIntent && movingUp && distFromBottom > UNPIN_MIN_DISTANCE_PX) ||
      (!heightChanged && movingUp && distFromBottom > UNPIN_MIN_DISTANCE_PX) ||
      unmeasuredExplicitMidScroll

    if (shouldUnpin) {
      return { nextPinned: false, shouldReanchorToBottom: false }
    }
    if (!nearBottom) {
      return { nextPinned: true, shouldReanchorToBottom: true }
    }
    return { nextPinned: true, shouldReanchorToBottom: false }
  }

  const shouldRepin = nearBottom && !(userUpIntent && movingUp)
  return {
    nextPinned: shouldRepin,
    shouldReanchorToBottom: false,
  }
}

function isEditableElement(el: Element | null): boolean {
  if (!el) return false
  const tag = el.tagName
  if (tag === 'TEXTAREA' || tag === 'INPUT' || tag === 'SELECT') return true
  return (el as HTMLElement).isContentEditable === true
}

/**
 * Tracks explicit user gestures that intend to scroll upward (mouse wheel up,
 * touch drag downward, scrollbar drag / middle-button drag, and PageUp /
 * ArrowUp / Home keys outside text inputs).
 */
export function attachUserScrollIntentListeners(
  scrollEl: HTMLElement,
  guard: ScrollGuardState,
  nowProvider: () => number = () => performance.now(),
): () => void {
  syncScrollGuardMetrics(guard, scrollEl)
  guard.userUpUntilMs = 0
  guard.draggingScrollbar = false

  let lastTouchY: number | null = null

  const onWheel = (event: WheelEvent) => {
    if (event.deltaY < 0) {
      guard.userUpUntilMs = nowProvider() + USER_SCROLL_UP_WINDOW_MS
    } else if (event.deltaY > 0) {
      guard.userUpUntilMs = 0
    }
  }

  const onTouchStart = (event: TouchEvent) => {
    lastTouchY = event.touches?.[0]?.clientY ?? null
  }

  const onTouchMove = (event: TouchEvent) => {
    const y = event.touches?.[0]?.clientY
    if (typeof y === 'number' && typeof lastTouchY === 'number') {
      if (y > lastTouchY + 4) {
        guard.userUpUntilMs = nowProvider() + USER_SCROLL_UP_WINDOW_MS
      } else if (y < lastTouchY - 4) {
        guard.userUpUntilMs = 0
      }
    }
    if (typeof y === 'number') {
      lastTouchY = y
    }
  }

  const onPointerDown = (event: PointerEvent) => {
    const rect = scrollEl.getBoundingClientRect()
    const nearScrollbar = rect.width > 0 && event.clientX >= rect.right - SCROLLBAR_HIT_WIDTH_PX
    if (event.button === 1 || nearScrollbar) {
      guard.draggingScrollbar = true
      guard.userUpUntilMs = nowProvider() + SCROLLBAR_DRAG_WINDOW_MS
    }
  }

  const onPointerUp = () => {
    guard.draggingScrollbar = false
  }

  const onKeyDown = (event: KeyboardEvent) => {
    if (isEditableElement(document.activeElement)) return
    if (event.key === 'PageUp' || event.key === 'Home' || event.key === 'ArrowUp') {
      guard.userUpUntilMs = nowProvider() + USER_SCROLL_UP_WINDOW_MS
    }
  }

  scrollEl.addEventListener('wheel', onWheel, { passive: true })
  scrollEl.addEventListener('touchstart', onTouchStart, { passive: true })
  scrollEl.addEventListener('touchmove', onTouchMove, { passive: true })
  scrollEl.addEventListener('pointerdown', onPointerDown, { passive: true })
  window.addEventListener('pointerup', onPointerUp, { passive: true })
  window.addEventListener('pointercancel', onPointerUp, { passive: true })
  window.addEventListener('keydown', onKeyDown, { passive: true })

  return () => {
    scrollEl.removeEventListener('wheel', onWheel)
    scrollEl.removeEventListener('touchstart', onTouchStart)
    scrollEl.removeEventListener('touchmove', onTouchMove)
    scrollEl.removeEventListener('pointerdown', onPointerDown)
    window.removeEventListener('pointerup', onPointerUp)
    window.removeEventListener('pointercancel', onPointerUp)
    window.removeEventListener('keydown', onKeyDown)
  }
}
