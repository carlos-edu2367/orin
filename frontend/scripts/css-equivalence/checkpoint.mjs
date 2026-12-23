import { existsSync, mkdirSync, readFileSync, renameSync, unlinkSync, writeFileSync } from 'node:fs'
import { dirname } from 'node:path'
import process from 'node:process'

/**
 * Atomically writes JSON to `filePath` by writing to a temporary sibling file
 * and renaming into place, preventing truncated/partial JSON on interruption.
 *
 * @param {string} filePath
 * @param {unknown} data
 * @param {number} [space]
 */
export function writeJsonAtomic(filePath, data, space) {
  mkdirSync(dirname(filePath), { recursive: true })
  const tmpPath = `${filePath}.${process.pid}.${Date.now()}.tmp`
  const serialized = space !== undefined ? JSON.stringify(data, null, space) : JSON.stringify(data)
  try {
    writeFileSync(tmpPath, serialized, 'utf8')
    renameSync(tmpPath, filePath)
  } catch (err) {
    try {
      if (existsSync(tmpPath)) {
        unlinkSync(tmpPath)
      }
    } catch {
      // ignore cleanup errors
    }
    throw err
  }
}

/**
 * Validates that an already-parsed screen capture payload is complete and
 * referentially intact for the expected screen ID and combination IDs.
 *
 * @param {any} payload
 * @param {string} expectedScreenId
 * @param {string[]} expectedComboIds
 * @returns {{
 *   valid: true
 *   stats: { combinations: number; elementsCaptured: number; pseudosCaptured: number; uniqueStyles: number }
 * } | {
 *   valid: false
 *   reason: string
 * }}
 */
export function validateScreenPayload(payload, expectedScreenId, expectedComboIds) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) {
    return { valid: false, reason: 'payload_not_object' }
  }
  if (payload.id !== expectedScreenId) {
    return { valid: false, reason: `screen_id_mismatch:${String(payload.id)}` }
  }
  if (!payload.styles || typeof payload.styles !== 'object' || Array.isArray(payload.styles)) {
    return { valid: false, reason: 'invalid_styles_pool' }
  }
  if (!payload.combinations || typeof payload.combinations !== 'object' || Array.isArray(payload.combinations)) {
    return { valid: false, reason: 'invalid_combinations_map' }
  }

  const actualKeys = Object.keys(payload.combinations)
  if (actualKeys.length !== expectedComboIds.length) {
    return {
      valid: false,
      reason: `combination_count_mismatch:${actualKeys.length}!=${expectedComboIds.length}`,
    }
  }

  let elementsCaptured = 0
  let pseudosCaptured = 0

  for (const comboId of expectedComboIds) {
    if (!Object.prototype.hasOwnProperty.call(payload.combinations, comboId)) {
      return { valid: false, reason: `missing_combination:${comboId}` }
    }
    const snap = payload.combinations[comboId]
    if (!snap || typeof snap !== 'object' || !Array.isArray(snap.elements)) {
      return { valid: false, reason: `invalid_snapshot:${comboId}` }
    }
    if (snap.elements.length === 0 && !comboId.includes('__state-')) {
      return { valid: false, reason: `empty_snapshot:${comboId}` }
    }
    for (const el of snap.elements) {
      if (!el || typeof el.id !== 'string' || typeof el.style !== 'string') {
        return { valid: false, reason: `invalid_element:${comboId}` }
      }
      if (!Object.prototype.hasOwnProperty.call(payload.styles, el.style)) {
        return { valid: false, reason: `missing_style_hash:${el.style}` }
      }
      elementsCaptured += 1
      if (el.pseudos && typeof el.pseudos === 'object') {
        for (const pseudoHash of Object.values(el.pseudos)) {
          if (typeof pseudoHash !== 'string' || !Object.prototype.hasOwnProperty.call(payload.styles, pseudoHash)) {
            return { valid: false, reason: `missing_pseudo_style_hash:${String(pseudoHash)}` }
          }
          pseudosCaptured += 1
        }
      }
    }
  }

  return {
    valid: true,
    stats: {
      combinations: expectedComboIds.length,
      elementsCaptured,
      pseudosCaptured,
      uniqueStyles: Object.keys(payload.styles).length,
    },
  }
}

/**
 * Loads and validates a persisted screen capture file from disk.
 *
 * @param {string} filePath
 * @param {string} expectedScreenId
 * @param {string[]} expectedComboIds
 */
export function loadValidScreenCapture(filePath, expectedScreenId, expectedComboIds) {
  if (!existsSync(filePath)) {
    return { valid: false, reason: 'missing' }
  }
  let parsed
  try {
    parsed = JSON.parse(readFileSync(filePath, 'utf8'))
  } catch (err) {
    return {
      valid: false,
      reason: `invalid_json:${err instanceof Error ? err.message : String(err)}`,
    }
  }
  return validateScreenPayload(parsed, expectedScreenId, expectedComboIds)
}
