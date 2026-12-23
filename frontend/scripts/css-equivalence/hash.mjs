import { createHash } from 'node:crypto'

/**
 * Deterministic canonical JSON serialization (keys sorted recursively).
 * @param {unknown} value
 * @returns {string}
 */
export function canonicalJson(value) {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value)
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJson(item)).join(',')}]`
  }
  const keys = Object.keys(value).sort()
  const entries = keys.map((key) => `${JSON.stringify(key)}:${canonicalJson(value[key])}`)
  return `{${entries.join(',')}}`
}

/**
 * Deterministic 16-char SHA-256 hex digest.
 * @param {string} text
 * @returns {string}
 */
export function sha256Short(text) {
  return createHash('sha256').update(text).digest('hex').slice(0, 16)
}

/**
 * Deduplicates computed style maps by SHA-256 hash so capture files remain compact.
 */
export class StylePool {
  constructor(initialEntries = {}) {
    /** @type {Map<string, Record<string, string>>} */
    this.map = new Map()
    for (const [hash, style] of Object.entries(initialEntries)) {
      this.map.set(hash, style)
    }
  }

  /**
   * Interns a style map and returns its canonical short hash.
   * @param {Record<string, string>} styleMap
   * @returns {string}
   */
  intern(styleMap) {
    const sorted = {}
    for (const key of Object.keys(styleMap).sort()) {
      sorted[key] = styleMap[key]
    }
    const serialized = JSON.stringify(sorted)
    const hash = sha256Short(serialized)
    if (!this.map.has(hash)) {
      this.map.set(hash, sorted)
    }
    return hash
  }

  /**
   * @param {string} hash
   * @returns {Record<string, string> | undefined}
   */
  get(hash) {
    return this.map.get(hash)
  }

  get size() {
    return this.map.size
  }

  /**
   * @returns {Record<string, Record<string, string>>}
   */
  toJSON() {
    const out = {}
    for (const key of Array.from(this.map.keys()).sort()) {
      out[key] = this.map.get(key)
    }
    return out
  }
}
