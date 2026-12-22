import { existsSync, readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative } from 'node:path'
import postcss from 'postcss'
import { BUILTIN_ACCENTS, BUILTIN_THEMES, GLASS_INTENSITIES } from './matrix.mjs'

/**
 * Resolves nested `var(--token, fallback)` expressions against a token map.
 * Supports multiple `var()` calls in one value, nested fallbacks, and cycle guards.
 *
 * @param {string} value
 * @param {Map<string, string>} tokenMap
 * @param {Set<string>} [stack]
 * @returns {string}
 */
export function resolveCssValue(value, tokenMap, stack = new Set()) {
  if (!value || !value.includes('var(')) {
    return normalizeCssWhitespace(value)
  }

  let out = ''
  let i = 0
  while (i < value.length) {
    const idx = value.indexOf('var(', i)
    if (idx === -1) {
      out += value.slice(i)
      break
    }
    out += value.slice(i, idx)

    // Find matching closing paren
    let depth = 1
    let j = idx + 4
    while (j < value.length && depth > 0) {
      const ch = value[j]
      if (ch === '(') depth += 1
      else if (ch === ')') depth -= 1
      j += 1
    }
    if (depth !== 0) {
      out += value.slice(idx)
      break
    }

    const inner = value.slice(idx + 4, j - 1)
    const commaIdx = findTopLevelComma(inner)
    const varName = (commaIdx === -1 ? inner : inner.slice(0, commaIdx)).trim()
    const fallback = commaIdx === -1 ? null : inner.slice(commaIdx + 1).trim()

    if (tokenMap.has(varName) && !stack.has(varName)) {
      const nextStack = new Set(stack)
      nextStack.add(varName)
      out += resolveCssValue(tokenMap.get(varName), tokenMap, nextStack)
    } else if (fallback !== null) {
      out += resolveCssValue(fallback, tokenMap, stack)
    } else {
      out += `var(${varName})`
    }

    i = j
  }

  return normalizeCssWhitespace(out)
}

function findTopLevelComma(text) {
  let depth = 0
  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i]
    if (ch === '(') depth += 1
    else if (ch === ')') depth -= 1
    else if (ch === ',' && depth === 0) return i
  }
  return -1
}

function normalizeCssWhitespace(value) {
  return String(value ?? '')
    .replace(/\s+/g, ' ')
    .replace(/\s*,\s*/g, ', ')
    .replace(/\(\s+/g, '(')
    .replace(/\s+\)/g, ')')
    .trim()
}

/**
 * Checks whether a root/theme selector applies to a given theme context.
 * @param {string} singleSelector
 * @param {{ theme: string; accent: string; glass: string; ambient: string }} ctx
 * @returns {boolean}
 */
function matchesThemeContext(singleSelector, ctx) {
  const s = singleSelector.trim()
  if (!s) return false

  // Skip local component overrides like `.orin-mascot`
  const stripped = s
    .replace(/:root/g, '')
    .replace(/\bhtml\b/g, '')
    .replace(/\[data-theme(?:="([^"]+)")?\]/g, '')
    .replace(/\[data-accent(?:="([^"]+)")?\]/g, '')
    .replace(/\[data-glass(?:="([^"]+)")?\]/g, '')
    .replace(/\[data-ambient(?:="([^"]+)")?\]/g, '')
    .replace(/\[data-theme-preference(?:="([^"]+)")?\]/g, '')
    .replace(/\[data-orin-protected\]/g, '')
    .trim()
  if (stripped.length > 0) return false

  // Ignore `[data-orin-protected]` specific selector branches when building root token table
  if (s.includes('[data-orin-protected]')) return false

  const themeMatches = Array.from(s.matchAll(/\[data-theme="([^"]+)"\]/g))
  for (const m of themeMatches) {
    if (m[1] !== ctx.theme) return false
  }
  const accentMatches = Array.from(s.matchAll(/\[data-accent="([^"]+)"\]/g))
  for (const m of accentMatches) {
    if (m[1] !== ctx.accent) return false
  }
  const glassMatches = Array.from(s.matchAll(/\[data-glass="([^"]+)"\]/g))
  for (const m of glassMatches) {
    if (m[1] !== ctx.glass) return false
  }
  const ambientMatches = Array.from(s.matchAll(/\[data-ambient="([^"]+)"\]/g))
  for (const m of ambientMatches) {
    if (m[1] !== ctx.ambient) return false
  }

  return true
}

/**
 * Builds the custom-property token map for a given theme context across one or more parsed CSS roots.
 * @param {Array<{ file: string; root: import('postcss').Root }>} parsedFiles
 * @param {{ theme: string; accent: string; glass: string; ambient: string }} ctx
 * @returns {Map<string, string>}
 */
function buildTokenMap(parsedFiles, ctx) {
  /** @type {Array<{ specificity: number; order: number; prop: string; value: string }>} */
  const candidates = []
  let order = 0

  for (const { root } of parsedFiles) {
    root.walkRules((rule) => {
      const parent = rule.parent
      if (parent && parent.type === 'atrule' && parent.name === 'keyframes') return
      const selectors = rule.selectors || [rule.selector]
      let bestSpec = -1
      for (const sel of selectors) {
        if (!matchesThemeContext(sel, ctx)) continue
        const attrCount = (sel.match(/\[data-/g) || []).length
        const spec = attrCount * 10 + (sel.includes(':root') ? 1 : 0)
        if (spec > bestSpec) bestSpec = spec
      }
      if (bestSpec < 0) return

      rule.walkDecls((decl) => {
        if (!decl.prop.startsWith('--')) return
        order += 1
        candidates.push({
          specificity: bestSpec,
          order,
          prop: decl.prop,
          value: decl.value.trim(),
        })
      })
    })
  }

  candidates.sort((a, b) => a.specificity - b.specificity || a.order - b.order)
  const map = new Map()
  for (const item of candidates) {
    map.set(item.prop, item.value)
  }
  return map
}

/**
 * Extracts non-custom declarations from a parsed CSS AST, keyed by (atRuleContext, selector, property, occurrence).
 * @param {import('postcss').Root} root
 * @param {Map<string, string>} tokenMap
 */
function extractResolvedDeclarations(root, tokenMap) {
  /** @type {Map<string, { selector: string; atRule: string; property: string; value: string; important: boolean }>} */
  const decls = new Map()
  /** @type {Map<string, number>} */
  const counts = new Map()

  root.walkRules((rule) => {
    const atParts = []
    let curr = rule.parent
    while (curr && curr.type !== 'root') {
      if (curr.type === 'atrule') {
        atParts.unshift(`@${curr.name} ${normalizeCssWhitespace(curr.params)}`)
      }
      curr = curr.parent
    }
    const atRule = atParts.join(' > ')
    const normalizedSelector = normalizeCssWhitespace(rule.selector)

    // Merge local custom properties defined inside the same rule
    /** @type {Map<string, string> | null} */
    let localTokens = null
    rule.walkDecls((decl) => {
      if (decl.prop.startsWith('--')) {
        if (!localTokens) localTokens = new Map(tokenMap)
        localTokens.set(decl.prop, decl.value.trim())
      }
    })
    const effectiveTokens = localTokens ?? tokenMap

    rule.walkDecls((decl) => {
      if (decl.prop.startsWith('--')) return
      const baseKey = `${atRule}||${normalizedSelector}||${decl.prop}`
      const occ = counts.get(baseKey) ?? 0
      counts.set(baseKey, occ + 1)
      const fullKey = `${baseKey}#${occ}`
      const resolved = resolveCssValue(decl.value, effectiveTokens)
      decls.set(fullKey, {
        selector: normalizedSelector,
        atRule,
        property: decl.prop,
        value: resolved,
        important: Boolean(decl.important),
      })
    })
  })

  return decls
}

function getStaticContexts() {
  const contexts = []
  for (const theme of BUILTIN_THEMES) {
    for (const accent of BUILTIN_ACCENTS) {
      contexts.push({ id: `${theme}/${accent}/standard/on`, theme, accent, glass: 'standard', ambient: 'on' })
    }
  }
  for (const theme of ['dark', 'light']) {
    for (const glass of GLASS_INTENSITIES) {
      if (glass === 'standard') continue
      contexts.push({ id: `${theme}/violet/${glass}/on`, theme, accent: 'violet', glass, ambient: 'on' })
    }
    contexts.push({ id: `${theme}/violet/standard/off`, theme, accent: 'violet', glass: 'standard', ambient: 'off' })
  }
  return contexts
}

/**
 * Compares two CSS strings statically by resolving `var()` across built-in themes.
 * @param {string} baseCss
 * @param {string} currCss
 * @param {string} [label]
 */
export function compareStaticCssStrings(baseCss, currCss, label = 'inline.css') {
  const baseRoot = postcss.parse(baseCss, { from: `base:${label}` })
  const currRoot = postcss.parse(currCss, { from: `current:${label}` })
  return compareParsedCssSets(
    [{ file: label, root: baseRoot }],
    [{ file: label, root: currRoot }],
  )
}

/**
 * Collects all `.css` files under a file or directory path.
 * @param {string} targetPath
 * @returns {Array<{ file: string; fullPath: string }>}
 */
function collectCssFiles(targetPath) {
  if (!existsSync(targetPath)) {
    throw new Error(`CSS path not found: ${targetPath}`)
  }
  const stat = statSync(targetPath)
  if (stat.isFile()) {
    return [{ file: 'single.css', fullPath: targetPath }]
  }
  const out = []
  function walk(dir) {
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      if (entry.name === 'node_modules' || entry.name === 'dist') continue
      const full = join(dir, entry.name)
      if (entry.isDirectory()) {
        walk(full)
      } else if (entry.isFile() && entry.name.endsWith('.css')) {
        out.push({ file: relative(targetPath, full).replace(/\\/g, '/'), fullPath: full })
      }
    }
  }
  walk(targetPath)
  out.sort((a, b) => a.file.localeCompare(b.file))
  return out
}

/**
 * Compares two CSS files or directories statically across all built-in theme/accent/glass/ambient contexts.
 * @param {string} basePath
 * @param {string} currPath
 */
export function compareStaticCssPaths(basePath, currPath) {
  const baseFiles = collectCssFiles(basePath).map((entry) => ({
    file: entry.file,
    root: postcss.parse(readFileSync(entry.fullPath, 'utf8'), { from: entry.fullPath }),
  }))
  const currFiles = collectCssFiles(currPath).map((entry) => ({
    file: entry.file,
    root: postcss.parse(readFileSync(entry.fullPath, 'utf8'), { from: entry.fullPath }),
  }))
  return compareParsedCssSets(baseFiles, currFiles)
}

/**
 * @param {Array<{ file: string; root: import('postcss').Root }>} baseFiles
 * @param {Array<{ file: string; root: import('postcss').Root }>} currFiles
 */
function compareParsedCssSets(baseFiles, currFiles) {
  const contexts = getStaticContexts()
  const baseByFile = new Map(baseFiles.map((f) => [f.file, f.root]))
  const currByFile = new Map(currFiles.map((f) => [f.file, f.root]))
  const allFiles = Array.from(new Set([...baseByFile.keys(), ...currByFile.keys()])).sort()

  const fileDiffs = []
  const diffs = []
  let comparedDeclarations = 0

  for (const file of allFiles) {
    if (!baseByFile.has(file)) {
      fileDiffs.push({ file, kind: 'added_in_current' })
      continue
    }
    if (!currByFile.has(file)) {
      fileDiffs.push({ file, kind: 'missing_in_current' })
      continue
    }
  }

  for (const ctx of contexts) {
    const baseTokens = buildTokenMap(baseFiles, ctx)
    const currTokens = buildTokenMap(currFiles, ctx)

    for (const file of allFiles) {
      const baseRoot = baseByFile.get(file)
      const currRoot = currByFile.get(file)
      if (!baseRoot || !currRoot) continue

      const baseDecls = extractResolvedDeclarations(baseRoot, baseTokens)
      const currDecls = extractResolvedDeclarations(currRoot, currTokens)
      const allKeys = Array.from(new Set([...baseDecls.keys(), ...currDecls.keys()])).sort()

      for (const key of allKeys) {
        const b = baseDecls.get(key)
        const c = currDecls.get(key)
        comparedDeclarations += 1
        if (!b && c) {
          diffs.push({
            file,
            context: ctx.id,
            atRule: c.atRule,
            selector: c.selector,
            property: c.property,
            kind: 'added',
            before: null,
            after: c.value,
          })
          continue
        }
        if (b && !c) {
          diffs.push({
            file,
            context: ctx.id,
            atRule: b.atRule,
            selector: b.selector,
            property: b.property,
            kind: 'removed',
            before: b.value,
            after: null,
          })
          continue
        }
        if (b.value !== c.value) {
          diffs.push({
            file,
            context: ctx.id,
            atRule: b.atRule,
            selector: b.selector,
            property: b.property,
            kind: 'value_changed',
            before: b.value,
            after: c.value,
          })
        }
      }
    }
  }

  return {
    hasDiffs: fileDiffs.length > 0 || diffs.length > 0,
    summary: {
      filesCompared: allFiles.length,
      contextsCompared: contexts.length,
      declarationsCompared: comparedDeclarations,
      fileDiffs: fileDiffs.length,
      declarationDiffs: diffs.length,
    },
    fileDiffs,
    diffs,
  }
}

export function formatStaticReport(result, options = {}) {
  const maxLines = options.maxLines ?? 200
  const s = result.summary
  const lines = [
    `Resumo static: arquivos=${s.filesCompared} contextos=${s.contextsCompared} declaracoes=${s.declarationsCompared}`,
    `Diferencas: arquivos=${s.fileDiffs} declaracoes=${s.declarationDiffs}`,
  ]
  for (const item of result.fileDiffs) {
    lines.push(`[ARQUIVO] ${item.file}: ${item.kind}`)
  }
  for (const item of result.diffs.slice(0, maxLines)) {
    const scope = item.atRule ? `${item.atRule} > ${item.selector}` : item.selector
    lines.push(
      `[CSS] ${item.file} | ${item.context} | ${scope} | ${item.property} (${item.kind}): ${JSON.stringify(item.before)} -> ${JSON.stringify(item.after)}`,
    )
  }
  if (result.diffs.length > maxLines) {
    lines.push(`... e mais ${result.diffs.length - maxLines} diferenca(s) omitidas.`)
  }
  return lines.join('\n')
}
