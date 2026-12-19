export type ScrollGuardState = {
  lastScrollTop: number
  lastScrollHeight: number
  userUpUntilMs: number
  draggingScrollbarUntilMs: number
  smoothScrollToBottomUntilMs: number
}

export const PIN_NEAR_BOTTOM_THRESHOLD_PX = 120
export const UNPIN_MIN_DISTANCE_PX = 24
export const USER_INTENT_UNPIN_MIN_DISTANCE_PX = 8
export const USER_SCROLL_UP_WINDOW_MS = 650
export const SCROLLBAR_DRAG_WINDOW_MS = 1500
export const SMOOTH_SCROLL_TO_BOTTOM_WINDOW_MS = 900
const SCROLLBAR_HIT_WIDTH_PX = 28

export function createScrollGuardState(scrollTop = 0, scrollHeight = 0): ScrollGuardState {
  return {
    lastScrollTop: scrollTop,
    lastScrollHeight: scrollHeight,
    userUpUntilMs: 0,
    draggingScrollbarUntilMs: 0,
    smoothScrollToBottomUntilMs: 0,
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
  guard.draggingScrollbarUntilMs = 0
}

export function hasActiveUserScrollUpIntent(
  guard: ScrollGuardState,
  nowMs: number = performance.now(),
): boolean {
  return nowMs < guard.userUpUntilMs || nowMs < guard.draggingScrollbarUntilMs
}

export function markSmoothScrollToBottom(
  guard: ScrollGuardState,
  nowMs: number = performance.now(),
): void {
  clearUserScrollUpIntent(guard)
  guard.smoothScrollToBottomUntilMs = nowMs + SMOOTH_SCROLL_TO_BOTTOM_WINDOW_MS
}

export function isSmoothScrollingToBottom(
  guard: ScrollGuardState,
  nowMs: number = performance.now(),
): boolean {
  return nowMs < guard.smoothScrollToBottomUntilMs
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
  const draggingScrollbar = nowMs < guard.draggingScrollbarUntilMs
  if (draggingScrollbar) {
    // Renew the scrollbar drag window while scroll events keep arriving,
    // so long drags never expire mid-drag, yet a swallowed pointerup still expires safely.
    guard.draggingScrollbarUntilMs = nowMs + SCROLLBAR_DRAG_WINDOW_MS
  }
  const userUpIntent = draggingScrollbar || nowMs < guard.userUpUntilMs
  const smoothScrollingToBottom = nowMs < guard.smoothScrollToBottomUntilMs

  guard.lastScrollTop = metrics.scrollTop
  guard.lastScrollHeight = metrics.scrollHeight

  if (smoothScrollingToBottom) {
    if (userUpIntent && movingUp) {
      guard.smoothScrollToBottomUntilMs = 0
      return { nextPinned: false, shouldReanchorToBottom: false }
    }
    if (nearBottom) {
      guard.smoothScrollToBottomUntilMs = 0
    }
    return { nextPinned: true, shouldReanchorToBottom: false }
  }

  if (currentlyPinned) {
    // Unpin if the user explicitly scrolled up (with a smaller threshold so incremental
    // trackpad/scrollbar scrolling unpins promptly), or if scrollTop moved up on a
    // stable-height viewport (e.g. keyboard/accessibility/synthetic scroll), or
    // if an unmeasured container was explicitly positioned mid-scroll.
    const unmeasuredExplicitMidScroll = prevHeight === 0 && metrics.scrollTop > 0 && !nearBottom
    const shouldUnpin =
      (userUpIntent && movingUp && distFromBottom > USER_INTENT_UNPIN_MIN_DISTANCE_PX) ||
      (!heightChanged && movingUp && distFromBottom > UNPIN_MIN_DISTANCE_PX) ||
      unmeasuredExplicitMidScroll

    if (shouldUnpin) {
      return { nextPinned: false, shouldReanchorToBottom: false }
    }
    if (!nearBottom) {
      if (userUpIntent) {
        return { nextPinned: true, shouldReanchorToBottom: false }
      }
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
  guard.draggingScrollbarUntilMs = 0
  guard.smoothScrollToBottomUntilMs = 0

  let lastTouchY: number | null = null

  const onWheel = (event: WheelEvent) => {
    if (event.deltaY < 0) {
      guard.smoothScrollToBottomUntilMs = 0
      guard.userUpUntilMs = nowProvider() + USER_SCROLL_UP_WINDOW_MS
    } else if (event.deltaY > 0) {
      guard.userUpUntilMs = 0
      guard.draggingScrollbarUntilMs = 0
    }
  }

  const onTouchStart = (event: TouchEvent) => {
    lastTouchY = event.touches?.[0]?.clientY ?? null
  }

  const onTouchMove = (event: TouchEvent) => {
    const y = event.touches?.[0]?.clientY
    if (typeof y === 'number' && typeof lastTouchY === 'number') {
      if (y > lastTouchY + 4) {
        guard.smoothScrollToBottomUntilMs = 0
        guard.userUpUntilMs = nowProvider() + USER_SCROLL_UP_WINDOW_MS
      } else if (y < lastTouchY - 4) {
        guard.userUpUntilMs = 0
        guard.draggingScrollbarUntilMs = 0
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
      const now = nowProvider()
      guard.smoothScrollToBottomUntilMs = 0
      guard.draggingScrollbarUntilMs = now + SCROLLBAR_DRAG_WINDOW_MS
      guard.userUpUntilMs = now + SCROLLBAR_DRAG_WINDOW_MS
    }
  }

  const clearScrollbarDrag = () => {
    guard.draggingScrollbarUntilMs = 0
  }

  const onWindowBlur = () => {
    guard.draggingScrollbarUntilMs = 0
  }

  const onKeyDown = (event: KeyboardEvent) => {
    if (isEditableElement(document.activeElement)) return
    if (event.key === 'PageUp' || event.key === 'Home' || event.key === 'ArrowUp') {
      guard.smoothScrollToBottomUntilMs = 0
      guard.userUpUntilMs = nowProvider() + USER_SCROLL_UP_WINDOW_MS
    }
  }

  scrollEl.addEventListener('wheel', onWheel, { passive: true })
  scrollEl.addEventListener('touchstart', onTouchStart, { passive: true })
  scrollEl.addEventListener('touchmove', onTouchMove, { passive: true })
  scrollEl.addEventListener('pointerdown', onPointerDown, { passive: true })
  window.addEventListener('pointerup', clearScrollbarDrag, { passive: true })
  window.addEventListener('pointercancel', clearScrollbarDrag, { passive: true })
  window.addEventListener('blur', onWindowBlur, { passive: true })
  window.addEventListener('keydown', onKeyDown, { passive: true })

  return () => {
    scrollEl.removeEventListener('wheel', onWheel)
    scrollEl.removeEventListener('touchstart', onTouchStart)
    scrollEl.removeEventListener('touchmove', onTouchMove)
    scrollEl.removeEventListener('pointerdown', onPointerDown)
    window.removeEventListener('pointerup', clearScrollbarDrag)
    window.removeEventListener('pointercancel', clearScrollbarDrag)
    window.removeEventListener('blur', onWindowBlur)
    window.removeEventListener('keydown', onKeyDown)
  }
}
