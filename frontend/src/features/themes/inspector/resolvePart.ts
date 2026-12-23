import {
  THEME_PARTS_CONTRACT,
  type ThemePartName,
} from '../contract/parts'

export interface ResolvedPartTarget {
  readonly part: ThemePartName
  readonly element: HTMLElement
}

/**
 * Specific leaf/extending parts are checked before broader base/container parts
 * so e.g. `.button.button--primary` always resolves to `button-primary`.
 */
const PART_MATCH_ORDER: readonly ThemePartName[] = [
  'button-primary',
  'icon-button',
  'button',
  'header',
  'sidebar',
  'composer',
  'modal',
  'popover',
  'tab',
  'chip',
  'badge',
  'field',
  'code-block',
  'tool-card',
  'bubble-user',
  'bubble-assistant',
  'card',
  'app',
] as const

interface CompiledPartMatcher {
  readonly part: ThemePartName
  readonly selector: string
}

function collectSelectorsForPart(part: ThemePartName): string[] {
  const def = THEME_PARTS_CONTRACT.parts[part]
  if (!def) return []
  const list: string[] = [...def.selectors]
  for (const variant of Object.values(def.variants ?? {})) {
    list.push(...variant.selectors)
  }
  return list
}

const PART_MATCHERS: readonly CompiledPartMatcher[] = PART_MATCH_ORDER
  .map((part) => ({
    part,
    selector: collectSelectorsForPart(part).join(', '),
  }))
  .filter((entry) => entry.selector.length > 0)

const ALL_PARTS_SELECTOR = PART_MATCHERS.map((entry) => entry.selector).join(', ')

const PROTECTED_SELECTOR = Object.values(THEME_PARTS_CONTRACT.protected ?? {})
  .flatMap((family) => family.selectors)
  .join(', ')

function safeMatches(el: Element, selector: string): boolean {
  if (!selector) return false
  try {
    return el.matches(selector)
  } catch {
    return false
  }
}

function safeClosest(el: Element, selector: string): Element | null {
  if (!selector) return null
  try {
    return el.closest(selector)
  } catch {
    return null
  }
}

export function isInsideThemeEditor(node: EventTarget | null): boolean {
  if (!(node instanceof Element)) return false
  return Boolean(node.closest('[data-theme-editor]'))
}

export function isInsideThemeInspector(node: EventTarget | null): boolean {
  if (!(node instanceof Element)) return false
  return Boolean(node.closest('[data-theme-inspector]'))
}

export function isInsideProtectedSurface(node: EventTarget | null): boolean {
  if (!(node instanceof Element)) return false
  if (node.closest('[data-orin-protected]')) return true
  if (PROTECTED_SELECTOR && safeClosest(node, PROTECTED_SELECTOR)) return true
  return false
}

export function isIgnoredByInspector(node: EventTarget | null): boolean {
  if (!(node instanceof Element)) return true
  return (
    isInsideThemeEditor(node)
    || isInsideThemeInspector(node)
    || isInsideProtectedSurface(node)
  )
}

function matchDirectPart(el: HTMLElement): ThemePartName | null {
  for (const matcher of PART_MATCHERS) {
    if (safeMatches(el, matcher.selector)) {
      return matcher.part
    }
  }
  return null
}

/**
 * Walks up from `start` and returns the innermost inspectable theme part element.
 * Returns `null` if `start` is inside `[data-theme-editor]`, `[data-theme-inspector]`,
 * or any protected surface (`[data-orin-protected]` or `parts.json` protected selectors).
 */
export function resolvePartForElement(start: EventTarget | null): ResolvedPartTarget | null {
  if (!(start instanceof Element)) return null
  if (isIgnoredByInspector(start)) return null

  let current: Element | null = start
  while (current && current !== document.documentElement && current !== document.body) {
    if (isIgnoredByInspector(current)) {
      return null
    }
    if (current instanceof HTMLElement) {
      const part = matchDirectPart(current)
      if (part) {
        return { part, element: current }
      }
    }
    current = current.parentElement
  }
  return null
}

function isElementVisibleForInspection(el: HTMLElement): boolean {
  if (!el.isConnected) return false
  const rect = el.getBoundingClientRect()
  if (rect.width <= 0 || rect.height <= 0) return false
  if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
    const style = window.getComputedStyle(el)
    if (style.display === 'none' || style.visibility === 'hidden') return false
    const opacity = Number.parseFloat(style.opacity)
    if (Number.isFinite(opacity) && opacity <= 0) return false
  }
  return true
}

/**
 * Collects visible inspectable part elements in DOM order for keyboard navigation.
 */
export function collectVisibleInspectableTargets(doc: Document = document): ResolvedPartTarget[] {
  if (!ALL_PARTS_SELECTOR) return []
  let candidates: Iterable<Element>
  try {
    candidates = doc.querySelectorAll(ALL_PARTS_SELECTOR)
  } catch {
    return []
  }

  const seen = new Set<HTMLElement>()
  const targets: ResolvedPartTarget[] = []

  for (const node of candidates) {
    if (!(node instanceof HTMLElement)) continue
    if (seen.has(node)) continue
    if (isIgnoredByInspector(node)) continue
    if (!isElementVisibleForInspection(node)) continue
    const part = matchDirectPart(node)
    if (!part) continue
    seen.add(node)
    targets.push({ part, element: node })
  }

  return targets
}
