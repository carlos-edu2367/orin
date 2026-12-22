import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import postcss from 'postcss'
import selectorParser from 'postcss-selector-parser'
import { describe, expect, it } from 'vitest'
import { BORDERLESS_SELECTORS, OUTPUT_PATH, buildThemePartsCss } from '../../scripts/theme-parts-css.mjs'
import { THEME_PARTS_CONTRACT } from '../../src/features/themes/contract/parts'

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND_ROOT = path.resolve(THIS_DIR, '../..')
const SRC_ROOT = path.join(FRONTEND_ROOT, 'src')

const EXCLUDED_CSS_FILES = new Set([
  'features/conversations/scene/scene.css',
  'styles/protectedSurface.css',
])

const PROPERTY_TO_VAR_SUFFIXES: Record<string, readonly string[]> = {
  background: ['bg'],
  color: ['color'],
  radius: ['radius'],
  border: ['border-color', 'border-width', 'border-style'],
  shadow: ['shadow'],
  frame: ['frame'],
}

/**
 * Explicit allowlist of `.is-*` classes that represent layout, sizing, visual variant
 * or focus/primary role rather than semantic status (danger, recording, paused,
 * failed, success, warning, selected, on/off, attached). Ordinary states belong here too: a composer that is running,
 * a local or remote account and a drawer in edit mode keep the theme and only change their own border.
 */
const NON_SEMANTIC_IS_CLASSES = new Set([
  'is-rail-collapsed',
  'is-mobile-open',
  'is-compact',
  'is-expanded',
  'is-icon',
  'is-quiet',
  'is-primary',
  'is-focused',
  'is-dragging',
  'is-resizing',
  'is-scrolling',
  'is-stacked',
  'is-dense',
  'is-floating',
  'is-narrow',
  'is-wide',
  'is-pinned',
  'is-empty',
  'is-running',
  'is-local',
  'is-remote',
  'is-editing',
])

const SEMANTIC_BEM_MODIFIER_RE =
  /--(?:danger|destructive|error|failed|fail|warning|warn|success|ok|recording|paused|running|active|selected|attached|on|off|conflict|alert|critical|shell|btw|blocked|degraded|offline|online)\b/i

const SEMANTIC_HAS_CLASS_RE =
  /^has-(?:running|error|failed|warning|warn|conflict|alert|danger|unread|pending)$/i

const SEMANTIC_ATTR_NAMES = new Set([
  'data-state',
  'data-status',
  'data-stage',
  'data-verdict',
  'data-caveats',
  'data-recoverable',
  'data-running',
  'data-merge-kind',
  'data-tool-group',
  'data-event-type',
  'aria-pressed',
  'aria-selected',
  'aria-current',
  'aria-invalid',
  'aria-checked',
])

const SEMANTIC_STATUS_VALUE_RE =
  /--(?:orin-)?(?:status-)?(?:danger|warn|warning|success|error|ok|info)(?:-[a-z0-9-]+)?\b|--(?:wb|pl)-(?:danger|warn|success)\b/i

const ALERT_CARD_CLASS_RE = /^(?:merge-card|merge-conflict-card)$/i

const FOCUS_BORDER_COLOR_RE =
  /--(?:orin-border-focus|orin-accent(?:-border|-strong)?|signal(?:-dim)?|wb-accent|accent(?:-primary)?)\b/i

function walkCssFiles(dir: string): string[] {
  const out: string[] = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      out.push(...walkCssFiles(full))
    } else if (entry.name.endsWith('.css')) {
      const rel = path.relative(SRC_ROOT, full).split(path.sep).join('/')
      if (!EXCLUDED_CSS_FILES.has(rel)) {
        out.push(full)
      }
    }
  }
  return out.sort()
}

function isInsideKeyframes(rule: postcss.Rule): boolean {
  let parent: postcss.AnyNode | postcss.Document | undefined = rule.parent
  while (parent && parent.type !== 'document') {
    if (parent.type === 'atrule' && /keyframes$/i.test(parent.name)) {
      return true
    }
    parent = parent.parent
  }
  return false
}

function extractVarCalls(value: string, prefix = '--orin-part-'): Array<{ name: string; inner: string }> {
  const calls: Array<{ name: string; inner: string }> = []
  let idx = 0
  while (idx < value.length) {
    const start = value.indexOf('var(', idx)
    if (start === -1) break
    let depth = 0
    let end = start + 4
    for (let i = start + 3; i < value.length; i++) {
      const ch = value[i]
      if (ch === '(') depth++
      else if (ch === ')') {
        depth--
        if (depth === 0) {
          end = i
          break
        }
      }
    }
    const inner = value.slice(start + 4, end).trim()
    const commaIdx = inner.indexOf(',')
    const name = (commaIdx === -1 ? inner : inner.slice(0, commaIdx)).trim()
    if (name.startsWith(prefix)) {
      calls.push({ name, inner })
    }
    idx = start + 4
  }
  return calls
}

function parseSelectorClassesAndAttrs(selectorText: string): {
  subjectClasses: string[]
  allClasses: string[]
  subjectAttrs: Array<{ attr: string; value: string }>
  hasFocusPseudoOrClass: boolean
  hasSubjectPseudoElement: boolean
  isEnhancedContrast: boolean
} {
  const subjectClasses: string[] = []
  const allClasses: string[] = []
  const subjectAttrs: Array<{ attr: string; value: string }> = []
  let hasFocusPseudoOrClass = false
  let hasSubjectPseudoElement = false
  const isEnhancedContrast = /data-chat-contrast\s*=\s*["']?enhanced["']?/i.test(selectorText)

  try {
    selectorParser((selectors) => {
      selectors.each((sel) => {
        const compounds: selectorParser.Node[][] = [[]]
        sel.each((node) => {
          if (node.type === 'combinator') {
            compounds.push([])
          } else {
            compounds[compounds.length - 1].push(node)
          }
        })

        const visitNodes = (
          nodes: selectorParser.Node[],
          isSubject: boolean,
          insideNot = false,
        ) => {
          for (const node of nodes) {
            if (node.type === 'class') {
              if (!insideNot) {
                allClasses.push(node.value)
                if (isSubject) subjectClasses.push(node.value)
                if (node.value === 'is-focused') hasFocusPseudoOrClass = true
              }
            } else if (node.type === 'attribute') {
              if (!insideNot && isSubject) {
                subjectAttrs.push({
                  attr: node.attribute.toLowerCase(),
                  value: (node.value ?? '').replace(/^['"]|['"]$/g, '').toLowerCase(),
                })
              }
            } else if (node.type === 'pseudo') {
              const lower = node.value.toLowerCase()
              if (isSubject && !insideNot && (lower.startsWith('::') || lower === ':before' || lower === ':after')) {
                hasSubjectPseudoElement = true
              }
              if (!insideNot && (lower === ':focus' || lower === ':focus-visible' || lower === ':focus-within')) {
                hasFocusPseudoOrClass = true
              }
              if (lower === ':is' || lower === ':where') {
                node.each((innerSel) => {
                  visitNodes(innerSel.nodes, isSubject, insideNot)
                })
              } else if (lower === ':not') {
                node.each((innerSel) => {
                  visitNodes(innerSel.nodes, isSubject, true)
                })
              }
            }
          }
        }

        compounds.forEach((nodes, index) => {
          visitNodes(nodes, index === compounds.length - 1, false)
        })
      })
    }).processSync(selectorText)
  } catch (error) {
    throw new Error(`Unparsable selector "${selectorText}"`, { cause: error })
  }

  return {
    subjectClasses,
    allClasses,
    subjectAttrs,
    hasFocusPseudoOrClass,
    hasSubjectPseudoElement,
    isEnhancedContrast,
  }
}

function isSemanticStateSelector(selectorText: string): { isSemantic: boolean; reason: string } {
  const parsed = parseSelectorClassesAndAttrs(selectorText)

  for (const cls of parsed.subjectClasses) {
    if (ALERT_CARD_CLASS_RE.test(cls)) {
      return { isSemantic: true, reason: `alert-card(.${cls})` }
    }
    if (cls.startsWith('is-') && !NON_SEMANTIC_IS_CLASSES.has(cls)) {
      return { isSemantic: true, reason: `semantic-class(.${cls})` }
    }
    if (SEMANTIC_HAS_CLASS_RE.test(cls)) {
      return { isSemantic: true, reason: `semantic-has(.${cls})` }
    }
    if (SEMANTIC_BEM_MODIFIER_RE.test(cls)) {
      return { isSemantic: true, reason: `semantic-modifier(.${cls})` }
    }
  }

  // Also check ancestor `.composer--shell` / `.composer--btw`
  for (const cls of parsed.allClasses) {
    if (cls === 'composer--shell' || cls === 'composer--btw') {
      return { isSemantic: true, reason: `semantic-ancestor(.${cls})` }
    }
  }

  for (const { attr, value } of parsed.subjectAttrs) {
    if (!SEMANTIC_ATTR_NAMES.has(attr)) continue
    if (attr === 'aria-pressed' || attr === 'aria-selected' || attr === 'aria-invalid' || attr === 'aria-checked') {
      if (value === 'true') {
        return { isSemantic: true, reason: `semantic-attr([${attr}="${value}"])` }
      }
      continue
    }
    if (attr === 'aria-current') {
      if (value !== 'false') {
        return { isSemantic: true, reason: `semantic-attr([${attr}])` }
      }
      continue
    }
    if (attr === 'data-running' || attr === 'data-caveats' || attr === 'data-recoverable') {
      if (value === 'true') {
        return { isSemantic: true, reason: `semantic-attr([${attr}="true"])` }
      }
      continue
    }
    return { isSemantic: true, reason: `semantic-attr([${attr}${value ? `="${value}"` : ''}])` }
  }

  return { isSemantic: false, reason: '' }
}

function buildClassToPartMap(): Map<string, string> {
  const map = new Map<string, string>()
  for (const [partName, def] of Object.entries(THEME_PARTS_CONTRACT.parts)) {
    for (const sel of def.selectors) {
      const m = sel.match(/^\.([a-zA-Z0-9_-]+)$/)
      if (m) map.set(m[1], partName)
    }
    for (const variant of Object.values(def.variants)) {
      for (const sel of variant.selectors) {
        const m = sel.match(/^\.([a-zA-Z0-9_-]+)$/)
        if (m) map.set(m[1], partName)
      }
    }
  }
  return map
}

function loadAllParsedCss(): Array<{ rel: string; root: postcss.Root }> {
  return walkCssFiles(SRC_ROOT).map((full) => ({
    rel: path.relative(SRC_ROOT, full).split(path.sep).join('/'),
    root: postcss.parse(fs.readFileSync(full, 'utf8'), { from: full }),
  }))
}

describe('theme part variables contract (CSS invariants)', () => {
  const parsedFiles = loadAllParsedCss()
  const classToPart = buildClassToPartMap()

  it('a) no semantic state rule or enhanced-contrast rule reads a base part variable without resetting it', () => {
    const violations: string[] = []
    const enhancedContrastResetVars = new Set<string>()
    const partResetsBySelector = new Map<string, Set<string>>()

    // First pass: collect custom-property resets (`--orin-part-*: initial`) per normalized selector
    for (const { root } of parsedFiles) {
      root.walkRules((rule) => {
        if (isInsideKeyframes(rule)) return
        const initialVars: string[] = []
        rule.walkDecls((decl) => {
          if (decl.prop.startsWith('--orin-part-') && decl.value.trim() === 'initial') {
            initialVars.push(decl.prop)
          }
        })
        if (initialVars.length === 0) return

        for (const sel of rule.selectors) {
          const norm = sel.replace(/\s+/g, ' ').trim()
          let set = partResetsBySelector.get(norm)
          if (!set) {
            set = new Set<string>()
            partResetsBySelector.set(norm, set)
          }
          for (const v of initialVars) {
            set.add(v)
            if (/data-chat-contrast\s*=\s*["']?enhanced["']?/i.test(norm)) {
              enhancedContrastResetVars.add(v)
            }
          }
        }
      })
    }

    // Second pass: inspect every rule in production CSS
    for (const { rel, root } of parsedFiles) {
      root.walkRules((rule) => {
        if (isInsideKeyframes(rule)) return
        const line = rule.source?.start?.line ?? 0

        const partDecls: Array<{ prop: string; value: string; vars: string[] }> = []
        const localInitialVars = new Set<string>()
        rule.walkDecls((decl) => {
          if (decl.prop.startsWith('--orin-part-') && decl.value.trim() === 'initial') {
            localInitialVars.add(decl.prop)
            return
          }
          if (decl.prop.startsWith('--')) return
          const calls = extractVarCalls(decl.value, '--orin-part-')
          if (calls.length > 0) {
            partDecls.push({
              prop: decl.prop,
              value: decl.value,
              vars: calls.map((c) => c.name),
            })
          }
        })

        for (const sel of rule.selectors) {
          const normSel = sel.replace(/\s+/g, ' ').trim()
          const parsed = parseSelectorClassesAndAttrs(normSel)

          // 1. Enhanced contrast must never read any --orin-part-*
          if (parsed.isEnhancedContrast && partDecls.length > 0) {
            for (const d of partDecls) {
              violations.push(
                `[enhanced-contrast] ${rel}:${line} (${normSel}) reads ${d.vars.join(', ')} in ${d.prop}`,
              )
            }
          }

          // 2. Semantic state selectors must never read --orin-part-*
          const semantic = isSemanticStateSelector(normSel)
          if (semantic.isSemantic && partDecls.length > 0) {
            for (const d of partDecls) {
              violations.push(
                `[${semantic.reason}] ${rel}:${line} (${normSel}) reads ${d.vars.join(', ')} in ${d.prop}`,
              )
            }
          }

          // 3. Any rule whose fallback value uses a semantic status token (danger/warn/success/error/info)
          // must never read --orin-part-*
          for (const d of partDecls) {
            if (SEMANTIC_STATUS_VALUE_RE.test(d.value)) {
              violations.push(
                `[status-token-fallback] ${rel}:${line} (${normSel}) reads ${d.vars.join(', ')} with status fallback in ${d.prop}: ${d.value}`,
              )
            }
          }

          // 4. `.is-primary` must never read `--orin-part-button-*` (must use `--orin-part-button-primary-*`)
          if (parsed.subjectClasses.includes('is-primary') && partDecls.length > 0) {
            for (const d of partDecls) {
              const wrongButtonVars = d.vars.filter(
                (v) => v.startsWith('--orin-part-button-') && !v.startsWith('--orin-part-button-primary-'),
              )
              if (wrongButtonVars.length > 0) {
                violations.push(
                  `[is-primary-wrong-part] ${rel}:${line} (${normSel}) reads ${wrongButtonVars.join(', ')} instead of --orin-part-button-primary-*`,
                )
              }
            }
          }

          // 5. Semantic state rules that style a part (e.g. `.button.is-recording`, `.card[data-state="failed"]`)
          // must reset inherited base painting vars (`--orin-part-<part>-bg` / `-color` / `-border-color`)
          // when they paint only a subset of those properties, so a custom theme cannot leak over the state.
          if (semantic.isSemantic && !parsed.isEnhancedContrast && !parsed.hasSubjectPseudoElement) {
            const matchedParts = new Set<string>()
            for (const cls of parsed.subjectClasses) {
              const part = classToPart.get(cls)
              if (part && part !== 'app') matchedParts.add(part)
            }
            if (matchedParts.size > 0) {
              const hasPaintDecl = rule.nodes.some(
                (n) =>
                  n.type === 'decl' &&
                  /^(?:background|background-color|color|border|border-color|border-left|border-left-color|box-shadow)$/.test(
                    n.prop,
                  ),
              )
              if (hasPaintDecl) {
                const resetsForSel = partResetsBySelector.get(normSel) ?? localInitialVars
                for (const part of matchedParts) {
                  const requiredReset = `--orin-part-${part}-bg`
                  const requiredBorderReset = `--orin-part-${part}-border-color`
                  const partDef = THEME_PARTS_CONTRACT.parts[part as keyof typeof THEME_PARTS_CONTRACT.parts]
                  const needsBg = partDef.properties.includes('background')
                  const needsBorder = partDef.properties.includes('border')
                  if (needsBg && !resetsForSel.has(requiredReset)) {
                    violations.push(
                      `[semantic-state-missing-reset] ${rel}:${line} (${normSel}) lacks \`${requiredReset}: initial\``,
                    )
                  }
                  if (partDef.properties.includes('color') && !resetsForSel.has(`--orin-part-${part}-color`)) {
                    violations.push(
                      `[semantic-state-missing-reset] ${rel}:${line} (${normSel}) lacks \`--orin-part-${part}-color: initial\``,
                    )
                  }
                  // A frame hides the border that carries the meaning of the state
                  if (partDef.properties.includes('frame') && !resetsForSel.has(`--orin-part-${part}-frame`)) {
                    violations.push(
                      `[semantic-state-missing-reset] ${rel}:${line} (${normSel}) lacks \`--orin-part-${part}-frame: initial\``,
                    )
                  }
                  if (needsBorder && !resetsForSel.has(requiredBorderReset)) {
                    violations.push(
                      `[semantic-state-missing-reset] ${rel}:${line} (${normSel}) lacks \`${requiredBorderReset}: initial\``,
                    )
                  }
                }
              }
            }
          }
        }
      })
    }

    // Enhanced contrast context must explicitly reset tool-card & bubble & card variables to initial
    for (const requiredEnhancedReset of [
      '--orin-part-tool-card-bg',
      '--orin-part-tool-card-border-color',
      '--orin-part-tool-card-radius',
    ]) {
      if (!enhancedContrastResetVars.has(requiredEnhancedReset)) {
        violations.push(
          `[enhanced-contrast-missing-reset] html[data-chat-contrast="enhanced"] must reset \`${requiredEnhancedReset}: initial\``,
        )
      }
    }

    expect(violations).toEqual([])
  })

  it('b) every part/property pair in parts.json has a CSS read point (including frame and full button-primary)', () => {
    const readVars = new Set<string>()
    const frameReadVars = new Set<string>()
    const buttonPrimaryProps = new Set<string>()

    for (const { root } of parsedFiles) {
      root.walkRules((rule) => {
        if (isInsideKeyframes(rule)) return
        const isButtonPrimarySelector = rule.selectors.some((sel) => {
          const parsed = parseSelectorClassesAndAttrs(sel)
          return parsed.subjectClasses.includes('button--primary')
        })

        rule.walkDecls((decl) => {
          if (decl.prop.startsWith('--')) {
            if (isButtonPrimarySelector) {
              for (const call of extractVarCalls(decl.value, '--orin-part-button-primary-')) {
                buttonPrimaryProps.add(call.name)
              }
            }
            return
          }
          const calls = extractVarCalls(decl.value, '--orin-part-')
          for (const call of calls) {
            readVars.add(call.name)
            if (decl.prop === 'border-image') {
              frameReadVars.add(call.name)
            }
            if (isButtonPrimarySelector && call.name.startsWith('--orin-part-button-primary-')) {
              buttonPrimaryProps.add(call.name)
            }
          }
        })
      })
    }

    const missing: string[] = []
    for (const [partName, partDef] of Object.entries(THEME_PARTS_CONTRACT.parts)) {
      for (const prop of partDef.properties) {
        const suffixes = PROPERTY_TO_VAR_SUFFIXES[prop] ?? []
        for (const suffix of suffixes) {
          const varName = `--orin-part-${partName}-${suffix}`
          if (prop === 'frame') {
            if (!frameReadVars.has(varName)) {
              missing.push(`${partName}.${prop} (${varName} in border-image)`)
            }
          } else if (!readVars.has(varName)) {
            missing.push(`${partName}.${prop} (${varName})`)
          }
        }
      }
    }

    for (const suffix of ['bg', 'color', 'radius', 'border-color', 'border-width', 'border-style', 'shadow', 'frame']) {
      const varName = `--orin-part-button-primary-${suffix}`
      if (!buttonPrimaryProps.has(varName)) {
        missing.push(`.button--primary wiring (${varName})`)
      }
    }

    expect(missing).toEqual([])
  })

  /**
   * `tests/equivalence/parts-respond.mjs` proves in Chromium that each selector obeys its variables. This keeps the
   * generated fallbacks it relies on in step with the contract.
   */
  it('themeParts.css is generated from parts.json, loads right after index.css and frames win over `border` shorthands', () => {
    const css = fs.readFileSync(OUTPUT_PATH, 'utf8').replaceAll('\r\n', '\n')
    expect(css, 'run node scripts/theme-parts-css.mjs').toBe(buildThemePartsCss(THEME_PARTS_CONTRACT))

    const main = fs.readFileSync(path.join(SRC_ROOT, 'main.tsx'), 'utf8')
    expect(main).toMatch(/import '\.\/styles\/index\.css'\s+import '\.\/styles\/themeParts\.css'/)

    // `border: ...` resets border-image, so a frame read outside the themed rule would never show
    const themed = 'html[data-custom-theme]'
    for (const { rel, root } of parsedFiles) {
      root.walkDecls('border-image', (decl) => {
        const selector = (decl.parent as postcss.Rule).selector
        if (decl.value.includes('--orin-part-')) expect(`${rel} ${selector}`).toContain(themed)
      })
    }
    expect([...BORDERLESS_SELECTORS]).toEqual([...BORDERLESS_SELECTORS].sort())
  })

  it('c) every focus rule with a focus ring keeps the ring outside var(--orin-part-*)', () => {
    const violations: string[] = []

    for (const { rel, root } of parsedFiles) {
      root.walkRules((rule) => {
        if (isInsideKeyframes(rule)) return
        const line = rule.source?.start?.line ?? 0
        const focusSelectors = rule.selectors.filter(
          (sel) => parseSelectorClassesAndAttrs(sel).hasFocusPseudoOrClass,
        )
        if (focusSelectors.length === 0) return

        rule.walkDecls((decl) => {
          if (decl.prop.startsWith('--')) return
          const calls = extractVarCalls(decl.value, '--orin-part-')
          if (calls.length === 0) return

          if (decl.prop === 'box-shadow') {
            for (const call of calls) {
              const hasFocusRingInsideVar =
                /--orin-focus-ring\b/.test(call.inner) ||
                /\b0\s+0\s+0\s+[1-9]\d*(?:\.\d+)?px\b/.test(call.inner)
              if (hasFocusRingInsideVar) {
                violations.push(
                  `[focus-ring-inside-var] ${rel}:${line} (${focusSelectors.join(', ')}) wraps focus ring inside ${call.name}: ${decl.value.replace(/\s+/g, ' ')}`,
                )
              }
            }
          }

          if (decl.prop === 'border' || decl.prop === 'border-color') {
            for (const call of calls) {
              if (FOCUS_BORDER_COLOR_RE.test(call.inner)) {
                violations.push(
                  `[focus-border-inside-var] ${rel}:${line} (${focusSelectors.join(', ')}) wraps focus border color inside ${call.name}: ${decl.value}`,
                )
              }
            }
          }
        })
      })
    }

    expect(violations).toEqual([])
  })
})
