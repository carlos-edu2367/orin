import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'

/**
 * Loads a capture from either a single JSON file or a capture directory (manifest.json + screens/*.json).
 * @param {string} capturePath
 */
export function loadCapture(capturePath) {
  if (!existsSync(capturePath)) {
    throw new Error(`Capture path not found: ${capturePath}`)
  }
  const stat = statSync(capturePath)
  if (stat.isFile()) {
    return JSON.parse(readFileSync(capturePath, 'utf8'))
  }
  const manifestPath = join(capturePath, 'manifest.json')
  if (!existsSync(manifestPath)) {
    throw new Error(`Capture directory missing manifest.json: ${capturePath}`)
  }
  const manifest = JSON.parse(readFileSync(manifestPath, 'utf8'))
  const screens = {}
  for (const screenId of manifest.screenIds || []) {
    const filePath = join(capturePath, 'screens', `${screenId}.json`)
    if (!existsSync(filePath)) {
      throw new Error(`Capture missing screen file: ${filePath}`)
    }
    screens[screenId] = JSON.parse(readFileSync(filePath, 'utf8'))
  }
  return {
    version: manifest.version ?? 1,
    meta: manifest.meta ?? {},
    screens,
  }
}

/**
 * Loads an exceptions JSON file. Supports either an array or `{ exceptions: [...] }`.
 * @param {string | null | undefined} allowPath
 */
export function loadExceptions(allowPath) {
  if (!allowPath) return []
  const raw = JSON.parse(readFileSync(allowPath, 'utf8'))
  if (Array.isArray(raw)) return raw
  if (raw && Array.isArray(raw.exceptions)) return raw.exceptions
  throw new Error(`Invalid allowlist JSON in ${allowPath}: expected array or { "exceptions": [...] }`)
}

/**
 * Matches a single field against a literal string or `/regex/flags` pattern.
 * @param {string | undefined | null} matcher
 * @param {string | undefined | null} actual
 * @returns {boolean}
 */
function matchField(matcher, actual) {
  if (matcher === undefined || matcher === null || matcher === '*') return true
  const actualStr = actual ?? ''
  if (typeof matcher === 'string' && matcher.length >= 2 && matcher.startsWith('/') && matcher.lastIndexOf('/') > 0) {
    const lastSlash = matcher.lastIndexOf('/')
    const pattern = matcher.slice(1, lastSlash)
    const flags = matcher.slice(lastSlash + 1)
    return new RegExp(pattern, flags).test(actualStr)
  }
  return matcher === actualStr
}

/**
 * Checks whether a style diff entry is covered by an allowlist exception rule.
 * @param {Record<string, unknown>} rule
 * @param {{ screen: string; combination: string; element: string; pseudo: string | null; property: string; before: string | null; after: string | null }} diffItem
 * @returns {boolean}
 */
export function matchesException(rule, diffItem) {
  if (!rule || typeof rule !== 'object') return false
  return (
    matchField(/** @type {string | undefined} */ (rule.screen), diffItem.screen) &&
    matchField(/** @type {string | undefined} */ (rule.combination), diffItem.combination) &&
    matchField(/** @type {string | undefined} */ (rule.element), diffItem.element) &&
    matchField(/** @type {string | undefined} */ (rule.pseudo), diffItem.pseudo ?? '') &&
    matchField(/** @type {string | undefined} */ (rule.property), diffItem.property) &&
    matchField(/** @type {string | undefined} */ (rule.before), diffItem.before ?? '') &&
    matchField(/** @type {string | undefined} */ (rule.after), diffItem.after ?? '')
  )
}

/**
 * Property diffs per pair of pooled style objects. The same pair repeats across thousands of elements, so each one
 * is compared only once.
 * @type {WeakMap<object, WeakMap<object, Array<[string, string | null, string | null]>>>}
 */
const styleDiffCache = new WeakMap()

/**
 * @param {Record<string, string>} baseStyle
 * @param {Record<string, string>} currStyle
 */
function changedProperties(baseStyle, currStyle) {
  let byCurrent = styleDiffCache.get(baseStyle)
  if (!byCurrent) {
    byCurrent = new WeakMap()
    styleDiffCache.set(baseStyle, byCurrent)
  }
  const cached = byCurrent.get(currStyle)
  if (cached) return cached
  /** @type {Array<[string, string | null, string | null]>} */
  const changes = []
  const keys = new Set([...Object.keys(baseStyle), ...Object.keys(currStyle)])
  for (const prop of Array.from(keys).sort()) {
    const before = prop in baseStyle ? baseStyle[prop] : null
    const after = prop in currStyle ? currStyle[prop] : null
    if (before !== after) changes.push([prop, before, after])
  }
  byCurrent.set(currStyle, changes)
  return changes
}

/**
 * A dangling style reference would compare as empty on both sides and pass silently, so it is an error.
 * @param {Record<string, Record<string, string>>} pool
 * @param {string} key
 * @param {string} where
 */
function pooledStyle(pool, key, where) {
  const style = pool[key]
  if (!style) throw new Error(`Capture references a missing style "${key}" (${where})`)
  return style
}

/**
 * Compares two resolved style objects and pushes property diffs.
 */
function diffStyleMaps({
  screen,
  combination,
  element,
  pseudo,
  baseStyle,
  currStyle,
  exceptions,
  styleDiffs,
  allowedDiffs,
}) {
  for (const [prop, before, after] of changedProperties(baseStyle, currStyle)) {
    const item = {
      screen,
      combination,
      element,
      pseudo,
      property: prop,
      before,
      after,
    }
    const matched = exceptions.find((rule) => matchesException(rule, item))
    if (matched) {
      allowedDiffs.push({ ...item, reason: matched.reason ?? 'allowlisted' })
    } else {
      styleDiffs.push(item)
    }
  }
}

/**
 * Compares two captures completely: screens, combinations, DOM structure, element styles and pseudo-element styles.
 *
 * @param {any} baseCapture
 * @param {any} currCapture
 * @param {Array<Record<string, unknown>>} [exceptions]
 */
export function diffCaptures(baseCapture, currCapture, exceptions = []) {
  const screenDiffs = []
  const combinationDiffs = []
  const structuralDiffs = []
  const styleDiffs = []
  const allowedDiffs = []

  const baseScreens = baseCapture?.screens ?? {}
  const currScreens = currCapture?.screens ?? {}
  const allScreenIds = Array.from(new Set([...Object.keys(baseScreens), ...Object.keys(currScreens)])).sort()

  let comparedScreens = 0
  let comparedCombinations = 0
  let comparedElements = 0
  let comparedPseudos = 0

  for (const screenId of allScreenIds) {
    const baseScreen = baseScreens[screenId]
    const currScreen = currScreens[screenId]

    if (!baseScreen) {
      screenDiffs.push({ screen: screenId, kind: 'added_in_current' })
      continue
    }
    if (!currScreen) {
      screenDiffs.push({ screen: screenId, kind: 'missing_in_current' })
      continue
    }

    comparedScreens += 1
    const basePool = baseScreen.styles ?? {}
    const currPool = currScreen.styles ?? {}
    const baseCombos = baseScreen.combinations ?? {}
    const currCombos = currScreen.combinations ?? {}
    const allComboIds = Array.from(new Set([...Object.keys(baseCombos), ...Object.keys(currCombos)])).sort()

    for (const comboId of allComboIds) {
      const baseCombo = baseCombos[comboId]
      const currCombo = currCombos[comboId]

      if (!baseCombo) {
        combinationDiffs.push({ screen: screenId, combination: comboId, kind: 'added_in_current' })
        continue
      }
      if (!currCombo) {
        combinationDiffs.push({ screen: screenId, combination: comboId, kind: 'missing_in_current' })
        continue
      }

      comparedCombinations += 1
      const baseElements = baseCombo.elements ?? []
      const currElements = currCombo.elements ?? []

      if (baseElements.length !== currElements.length) {
        structuralDiffs.push({
          screen: screenId,
          combination: comboId,
          kind: 'element_count_mismatch',
          baseCount: baseElements.length,
          currentCount: currElements.length,
        })
      }

      const maxLen = Math.max(baseElements.length, currElements.length)
      const baseById = new Map()
      const currById = new Map()
      for (const el of baseElements) baseById.set(el.id, el)
      for (const el of currElements) currById.set(el.id, el)

      // Strict positional identity check to detect reordering, additions, or removals
      for (let i = 0; i < maxLen; i += 1) {
        const b = baseElements[i]
        const c = currElements[i]
        if (!b && c) {
          structuralDiffs.push({
            screen: screenId,
            combination: comboId,
            kind: 'element_added',
            index: i,
            element: c.id,
          })
          continue
        }
        if (b && !c) {
          structuralDiffs.push({
            screen: screenId,
            combination: comboId,
            kind: 'element_removed',
            index: i,
            element: b.id,
          })
          continue
        }
        if (b.id !== c.id) {
          structuralDiffs.push({
            screen: screenId,
            combination: comboId,
            kind: 'element_identity_mismatch',
            index: i,
            baseElement: b.id,
            currentElement: c.id,
          })
        }
      }

      // Compare styles for all elements present in both sides (by identity)
      for (const [elId, b] of baseById.entries()) {
        const c = currById.get(elId)
        if (!c) continue
        comparedElements += 1

        if (b.style !== c.style || basePool !== currPool) {
          const baseStyle = pooledStyle(basePool, b.style, `base, ${screenId}, ${elId}`)
          const currStyle = pooledStyle(currPool, c.style, `current, ${screenId}, ${elId}`)
          diffStyleMaps({
            screen: screenId,
            combination: comboId,
            element: elId,
            pseudo: null,
            baseStyle,
            currStyle,
            exceptions,
            styleDiffs,
            allowedDiffs,
          })
        }

        const basePseudos = b.pseudos ?? {}
        const currPseudos = c.pseudos ?? {}
        const allPseudos = Array.from(new Set([...Object.keys(basePseudos), ...Object.keys(currPseudos)])).sort()
        for (const pseudo of allPseudos) {
          const bHash = basePseudos[pseudo]
          const cHash = currPseudos[pseudo]
          if (!bHash && cHash) {
            structuralDiffs.push({
              screen: screenId,
              combination: comboId,
              kind: 'pseudo_added',
              element: elId,
              pseudo,
            })
            continue
          }
          if (bHash && !cHash) {
            structuralDiffs.push({
              screen: screenId,
              combination: comboId,
              kind: 'pseudo_removed',
              element: elId,
              pseudo,
            })
            continue
          }
          comparedPseudos += 1
          const baseStyle = pooledStyle(basePool, bHash, `base, ${screenId}, ${elId}${pseudo}`)
          const currStyle = pooledStyle(currPool, cHash, `current, ${screenId}, ${elId}${pseudo}`)
          diffStyleMaps({
            screen: screenId,
            combination: comboId,
            element: elId,
            pseudo,
            baseStyle,
            currStyle,
            exceptions,
            styleDiffs,
            allowedDiffs,
          })
        }
      }
    }
  }

  const hasUnallowedDiffs =
    screenDiffs.length > 0 ||
    combinationDiffs.length > 0 ||
    structuralDiffs.length > 0 ||
    styleDiffs.length > 0

  return {
    hasUnallowedDiffs,
    summary: {
      comparedScreens,
      comparedCombinations,
      comparedElements,
      comparedPseudos,
      screenDiffs: screenDiffs.length,
      combinationDiffs: combinationDiffs.length,
      structuralDiffs: structuralDiffs.length,
      styleDiffs: styleDiffs.length,
      allowedDiffs: allowedDiffs.length,
    },
    screenDiffs,
    combinationDiffs,
    structuralDiffs,
    styleDiffs,
    allowedDiffs,
  }
}

/**
 * Lists the screens of a capture directory. An interrupted capture has no manifest.json yet; its finished screen
 * files are still valid, because each one is written atomically.
 * @param {string} dir
 * @returns {string[]}
 */
function listCapturedScreens(dir) {
  const manifestPath = join(dir, 'manifest.json')
  if (existsSync(manifestPath)) return JSON.parse(readFileSync(manifestPath, 'utf8')).screenIds ?? []
  const screensDir = join(dir, 'screens')
  if (!existsSync(screensDir)) return []
  return readdirSync(screensDir)
    .filter((name) => name.endsWith('.json'))
    .map((name) => name.slice(0, -'.json'.length))
}

/**
 * Compares two captures one screen at a time, because each screen file can exceed 60 MB. Without `only`, a screen
 * present on a single side is reported as a difference.
 *
 * @param {string} basePath
 * @param {string} currPath
 * @param {Array<Record<string, unknown>>} [exceptions]
 * @param {string[] | null} [only]
 */
export function diffCapturePaths(basePath, currPath, exceptions = [], only = null) {
  for (const path of [basePath, currPath]) {
    if (!existsSync(path)) throw new Error(`Capture path not found: ${path}`)
  }
  if (statSync(basePath).isFile() || statSync(currPath).isFile()) {
    const pick = (capture) =>
      only
        ? { ...capture, screens: Object.fromEntries(only.flatMap((id) => (capture.screens?.[id] ? [[id, capture.screens[id]]] : []))) }
        : capture
    return diffCaptures(pick(loadCapture(basePath)), pick(loadCapture(currPath)), exceptions)
  }

  const baseIds = new Set(listCapturedScreens(basePath))
  const currIds = new Set(listCapturedScreens(currPath))
  const ids = only ?? Array.from(new Set([...baseIds, ...currIds])).sort()
  if (ids.length === 0) throw new Error('No captured screens to compare')
  const missing = only?.filter((id) => !baseIds.has(id) || !currIds.has(id)) ?? []
  if (missing.length > 0) throw new Error(`Screens not captured on both sides: ${missing.join(', ')}`)

  const readScreen = (dir, known, id) =>
    known.has(id) ? { screens: { [id]: JSON.parse(readFileSync(join(dir, 'screens', `${id}.json`), 'utf8')) } } : { screens: {} }

  const total = diffCaptures({ screens: {} }, { screens: {} })
  for (const id of ids) {
    const partial = diffCaptures(readScreen(basePath, baseIds, id), readScreen(currPath, currIds, id), exceptions)
    total.hasUnallowedDiffs ||= partial.hasUnallowedDiffs
    for (const key of Object.keys(total.summary)) total.summary[key] += partial.summary[key]
    for (const list of ['screenDiffs', 'combinationDiffs', 'structuralDiffs', 'styleDiffs', 'allowedDiffs']) {
      for (const item of partial[list]) total[list].push(item)
    }
  }
  return total
}

/**
 * Formats a human-readable diff report for stdout.
 * @param {ReturnType<typeof diffCaptures>} result
 * @param {{ maxLines?: number }} [options]
 * @returns {string}
 */
export function formatDiffReport(result, options = {}) {
  const maxLines = options.maxLines ?? 200
  const lines = []
  const s = result.summary
  lines.push(
    `Resumo diff: telas=${s.comparedScreens} combinacoes=${s.comparedCombinations} elementos=${s.comparedElements} pseudos=${s.comparedPseudos}`,
  )
  lines.push(
    `Diferencas: telas=${s.screenDiffs} combinacoes=${s.combinationDiffs} estrutura=${s.structuralDiffs} estilos=${s.styleDiffs} excecoes_permitidas=${s.allowedDiffs}`,
  )

  for (const item of result.screenDiffs) {
    lines.push(`[TELA] ${item.screen}: ${item.kind}`)
  }
  for (const item of result.combinationDiffs) {
    lines.push(`[COMBINACAO] ${item.screen} | ${item.combination}: ${item.kind}`)
  }
  for (const item of result.structuralDiffs.slice(0, maxLines)) {
    if (item.kind === 'element_count_mismatch') {
      lines.push(
        `[DOM] ${item.screen} | ${item.combination}: contagem base=${item.baseCount} atual=${item.currentCount}`,
      )
    } else if (item.kind === 'element_identity_mismatch') {
      lines.push(
        `[DOM] ${item.screen} | ${item.combination} | #${item.index}: base=${item.baseElement} atual=${item.currentElement}`,
      )
    } else {
      lines.push(
        `[DOM] ${item.screen} | ${item.combination}: ${item.kind} ${item.element ?? ''}${item.pseudo ?? ''}`,
      )
    }
  }

  for (const item of result.styleDiffs.slice(0, maxLines)) {
    const target = item.pseudo ? `${item.element}${item.pseudo}` : item.element
    lines.push(
      `[ESTILO] ${item.screen} | ${item.combination} | ${target} | ${item.property}: ${JSON.stringify(item.before)} -> ${JSON.stringify(item.after)}`,
    )
  }

  if (result.styleDiffs.length > maxLines) {
    lines.push(`... e mais ${result.styleDiffs.length - maxLines} diferenca(s) de estilo omitidas.`)
  }

  return lines.join('\n')
}
