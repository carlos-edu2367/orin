import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'

/** Room the two arrows take once they are shown (2 x 26px button + 2 x 4px gap, see sessions.css). */
export const TAB_ARROWS_WIDTH = 60
/** How much of the visible strip one click on an arrow moves. */
const ARROW_STEP = 0.7
/** Pixels per line for mice that report the wheel in lines instead of pixels. */
const WHEEL_LINE_PX = 32

export type TabStripScroll = { overflowing: boolean; canLeft: boolean; canRight: boolean }

const AT_REST: TabStripScroll = { overflowing: false, canLeft: false, canRight: false }

/**
 * Keeps every pinned tab reachable when they do not fit: the wheel scrolls the strip sideways, two arrows show up only
 * while there is something to scroll to, and the open session's tab is always brought into view.
 */
export function useTabStripScroll(activeId: string | null, tabsKey: string) {
  const stripRef = useRef<HTMLDivElement | null>(null)
  const [scroll, setScroll] = useState<TabStripScroll>(AT_REST)
  const arrowsShown = useRef(false)
  const hasTabs = tabsKey !== ''

  const measure = useCallback(() => {
    const strip = stripRef.current
    if (!strip) return
    // The arrows take room from the strip itself; without giving it back they would keep themselves on the screen.
    const room = strip.clientWidth + (arrowsShown.current ? TAB_ARROWS_WIDTH : 0)
    const overflowing = strip.scrollWidth > room + 1
    const next: TabStripScroll = {
      overflowing,
      canLeft: overflowing && strip.scrollLeft > 1,
      canRight: overflowing && strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 1,
    }
    arrowsShown.current = overflowing
    setScroll((prev) => (
      prev.overflowing === next.overflowing && prev.canLeft === next.canLeft && prev.canRight === next.canRight ? prev : next
    ))
  }, [])

  const revealActive = useCallback(() => {
    const strip = stripRef.current
    const tab = strip?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')
    if (!strip || !tab) return
    // Moves only the strip. `scrollIntoView` would also scroll the page around it.
    const box = strip.getBoundingClientRect()
    const rect = tab.getBoundingClientRect()
    if (rect.left < box.left) strip.scrollLeft -= box.left - rect.left
    else if (rect.right > box.right) strip.scrollLeft += rect.right - box.right
  }, [])

  // `overflowing` is here because the arrows narrow the strip and can cover a tab that was just revealed.
  useLayoutEffect(() => {
    measure()
    revealActive()
  }, [activeId, tabsKey, scroll.overflowing, measure, revealActive])

  // The open tab keeps its full width, so it grows when the real title arrives after the page has loaded.
  useEffect(() => {
    const tab = stripRef.current?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]')
    if (!tab || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => { measure(); revealActive() })
    observer.observe(tab)
    return () => observer.disconnect()
  }, [activeId, tabsKey, measure, revealActive])

  useEffect(() => {
    const strip = stripRef.current
    if (!hasTabs || !strip) return
    const onWheel = (event: WheelEvent) => {
      if (event.ctrlKey || strip.scrollWidth <= strip.clientWidth) return
      if (Math.abs(event.deltaY) <= Math.abs(event.deltaX)) return
      event.preventDefault()
      strip.scrollLeft += event.deltaMode === 1 ? event.deltaY * WHEEL_LINE_PX : event.deltaY
    }
    // React registers wheel listeners as passive, and those cannot stop the page from scrolling along.
    strip.addEventListener('wheel', onWheel, { passive: false })
    strip.addEventListener('scroll', measure, { passive: true })
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(() => { measure(); revealActive() })
    observer?.observe(strip)
    return () => {
      strip.removeEventListener('wheel', onWheel)
      strip.removeEventListener('scroll', measure)
      observer?.disconnect()
    }
  }, [hasTabs, measure, revealActive])

  const step = useCallback((direction: -1 | 1) => {
    const strip = stripRef.current
    if (!strip) return
    strip.scrollLeft += direction * Math.max(80, Math.round(strip.clientWidth * ARROW_STEP))
    measure()
  }, [measure])

  return { stripRef, scroll, step }
}
