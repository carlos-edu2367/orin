import { act, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createBrowserApiClient } from '../../../api/client'
import { PinnedSessionTabs } from '../PinnedSessionTabs'
import { pinSession, resetSessionStore } from '../sessionStore'

/** jsdom has no layout: tabs are 100px wide, side by side, in a strip `VIEW` wide. */
const TAB = 100
const ARROWS = 60
let view = 400

function mockLayout() {
  const isStrip = (el: Element) => el.classList.contains('session-tabs')
  const tabsOf = (el: Element) => el.querySelectorAll('[role="tab"]').length
  const shown = () => (document.querySelector('[data-testid="session-tabs-right"]') ? ARROWS : 0)
  const width = () => view - shown()
  vi.spyOn(Element.prototype, 'clientWidth', 'get').mockImplementation(function (this: Element) {
    return isStrip(this) ? width() : 0
  })
  vi.spyOn(Element.prototype, 'scrollWidth', 'get').mockImplementation(function (this: Element) {
    return isStrip(this) ? Math.max(width(), tabsOf(this) * TAB) : 0
  })
  let left = 0
  vi.spyOn(Element.prototype, 'scrollLeft', 'get').mockImplementation(() => left)
  vi.spyOn(Element.prototype, 'scrollLeft', 'set').mockImplementation(function (this: Element, value: number) {
    left = Math.max(0, Math.min(value, tabsOf(this) * TAB - width()))
    this.dispatchEvent(new Event('scroll'))
  })
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    if (isStrip(this)) return new DOMRect(0, 0, width(), 30)
    const index = this.getAttribute('data-tab-index')
    return index === null ? new DOMRect() : new DOMRect(Number(index) * TAB - left, 0, TAB, 30)
  })
  return { left: () => left }
}

function renderTabs(count: number, open = 0) {
  act(() => {
    for (let i = 0; i < count; i += 1) pinSession({ id: `c${i}`, title: `Conversa ${i}`, mode: 'code', projectId: null })
  })
  const page = <PinnedSessionTabs client={createBrowserApiClient()} />
  return render(
    <MemoryRouter initialEntries={[`/chats/c${open}`]}>
      <Routes><Route path="/chats/:id" element={page} /></Routes>
    </MemoryRouter>,
  )
}

const strip = () => screen.getByRole('tablist')

describe('pinned tabs that do not fit', () => {
  beforeEach(() => { view = 400; window.localStorage.clear(); resetSessionStore() })
  afterEach(() => { vi.restoreAllMocks(); resetSessionStore() })

  it('shows no arrows while every tab fits, and leaves the wheel alone', () => {
    const layout = mockLayout()
    renderTabs(4)
    expect(screen.queryByTestId('session-tabs-left')).toBeNull()
    expect(screen.queryByTestId('session-tabs-right')).toBeNull()
    expect(fireEvent.wheel(strip(), { deltaY: 200 })).toBe(true)
    expect(layout.left()).toBe(0)
  })

  it('the mouse wheel scrolls the strip and reaches the last tab', () => {
    const layout = mockLayout()
    renderTabs(9)
    expect(screen.getByTestId('session-tabs-left')).toBeDisabled()
    expect(screen.getByTestId('session-tabs-right')).toBeEnabled()
    expect(fireEvent.wheel(strip(), { deltaY: 5000 })).toBe(false)
    expect(layout.left()).toBe(9 * TAB - (view - ARROWS))
    expect(screen.getByTestId('session-tabs-left')).toBeEnabled()
    expect(screen.getByTestId('session-tabs-right')).toBeDisabled()
  })

  it('the arrows move the strip both ways', () => {
    const layout = mockLayout()
    renderTabs(9)
    fireEvent.click(screen.getByTestId('session-tabs-right'))
    expect(layout.left()).toBeGreaterThan(0)
    fireEvent.click(screen.getByTestId('session-tabs-left'))
    expect(layout.left()).toBe(0)
  })

  it('brings the tab of the open session into view, even when it is the last one', () => {
    const layout = mockLayout()
    renderTabs(9, 8)
    const rect = screen.getByTestId('session-tab-c8').getBoundingClientRect()
    expect(rect.right).toBeLessThanOrEqual(view - ARROWS)
    expect(layout.left()).toBe(9 * TAB - (view - ARROWS))
  })

  it('keeps the open tab in view when it grows after its real title arrives', () => {
    const watched = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly notify: () => void) {}
      observe(el: Element) { watched.set(el, this.notify) }
      unobserve() {}
      disconnect() {}
    })
    const layout = mockLayout()
    renderTabs(9, 8)
    strip().scrollLeft = 100
    act(() => watched.get(screen.getByTestId('session-tab-c8'))?.())
    expect(layout.left()).toBe(9 * TAB - (view - ARROWS))
    vi.unstubAllGlobals()
  })

  it('a scroll made by the person is not undone', () => {
    const layout = mockLayout()
    renderTabs(9, 8)
    fireEvent.wheel(strip(), { deltaY: -5000 })
    expect(layout.left()).toBe(0)
  })
})
