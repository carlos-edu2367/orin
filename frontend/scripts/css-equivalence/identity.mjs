export const TOOL_STYLE_IDS = new Set(['orin-equiv-freeze', 'orin-equiv-inject'])

export const IGNORED_TAGS = new Set([
  'SCRIPT',
  'STYLE',
  'LINK',
  'META',
  'TITLE',
  'HEAD',
  'NOSCRIPT',
  'TEMPLATE',
])

export const PSEUDO_ELEMENTS = ['::before', '::after', '::placeholder', '::marker']

/**
 * Builds a deterministic structural segment for an element using tag, sorted classes
 * and sibling index. Attributes (including data-orin-protected) are intentionally excluded.
 *
 * @param {string} tagName
 * @param {Iterable<string>} classList
 * @param {number} siblingIndex
 * @returns {string}
 */
export function buildElementSegment(tagName, classList, siblingIndex) {
  const tag = String(tagName || 'unknown').toLowerCase()
  const uniqueSortedClasses = Array.from(
    new Set(
      Array.from(classList || [])
        .map((cls) => String(cls).trim())
        .filter(Boolean),
    ),
  ).sort()
  const classSuffix = uniqueSortedClasses.length > 0 ? `.${uniqueSortedClasses.join('.')}` : ''
  return `${tag}${classSuffix}[${siblingIndex}]`
}

/**
 * Determines whether a DOM node should be skipped during capture.
 * @param {string} tagName
 * @param {string} [elementId]
 * @returns {boolean}
 */
export function shouldIgnoreElement(tagName, elementId = '') {
  const upper = String(tagName || '').toUpperCase()
  if (IGNORED_TAGS.has(upper)) return true
  if (elementId && TOOL_STYLE_IDS.has(elementId)) return true
  return false
}

/**
 * Determines whether a computed CSS property should be included in visual equivalence.
 * Custom properties (`--*`) are excluded because Wave 1 intentionally introduces new
 * `--orin-*` tokens without changing computed visual styles.
 *
 * @param {string} propertyName
 * @returns {boolean}
 */
export function shouldIncludeProperty(propertyName) {
  if (!propertyName || typeof propertyName !== 'string') return false
  if (propertyName.startsWith('--')) return false
  return true
}
