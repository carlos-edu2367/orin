import { mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { chromium } from '@playwright/test'
import { injectControlStyles, installDeterminismInitScript, waitForStableDom } from './collector.mjs'
import { installEquivalenceMocks } from './mocks.mjs'
import { resolveScreens } from './screens.mjs'
import { startViteServer } from './server.mjs'

/**
 * Extracts flattened `{ part, selector }` pairs from a parts.json v1 object
 * (including any `variants.<name>.selectors` entries).
 * Format: `{ "version": 1, "parts": { "<part>": { "selectors": ["..."], ... } } }`.
 *
 * @param {any} partsJson
 * @returns {Array<{ part: string; selector: string }>}
 */
export function extractPartSelectors(partsJson) {
  if (!partsJson || partsJson.version !== 1 || !partsJson.parts || typeof partsJson.parts !== 'object') {
    throw new Error('Invalid parts.json: expected { "version": 1, "parts": { "<part>": { "selectors": [...] } } }')
  }
  const out = []
  for (const [partName, def] of Object.entries(partsJson.parts)) {
    const selectors = Array.isArray(def?.selectors) ? def.selectors : []
    for (const selector of selectors) {
      if (typeof selector === 'string' && selector.trim()) {
        out.push({ part: partName, selector: selector.trim() })
      }
    }
    if (def?.variants && typeof def.variants === 'object') {
      for (const variantDef of Object.values(def.variants)) {
        const vSelectors = Array.isArray(variantDef?.selectors) ? variantDef.selectors : []
        for (const selector of vSelectors) {
          if (typeof selector === 'string' && selector.trim()) {
            out.push({ part: partName, selector: selector.trim() })
          }
        }
      }
    }
  }
  return out
}

/**
 * Extracts flattened `{ family, selector }` pairs from `neutral` or `protected` blocks.
 * Format: `{ "<family>": { "selectors": ["..."], "reason": "..." } }`.
 *
 * @param {any} block
 * @returns {Array<{ family: string; selector: string }>}
 */
function extractFamilySelectors(block) {
  if (!block || typeof block !== 'object') return []
  const out = []
  for (const [familyName, def] of Object.entries(block)) {
    const selectors = Array.isArray(def?.selectors) ? def.selectors : []
    for (const selector of selectors) {
      if (typeof selector === 'string' && selector.trim()) {
        out.push({ family: familyName, selector: selector.trim() })
      }
    }
  }
  return out
}

/**
 * Extracts all selector groups (`parts`, `neutral`, `protected`) from `parts.json` v1.
 *
 * @param {any} partsJson
 */
export function extractCoverageSelectors(partsJson) {
  const parts = extractPartSelectors(partsJson)
  const neutral = extractFamilySelectors(partsJson?.neutral)
  const protectedSelectors = extractFamilySelectors(partsJson?.protected)
  return { parts, neutral, protected: protectedSelectors }
}

function pct(num, den) {
  return den > 0 ? Number(((num / den) * 100).toFixed(2)) : 100
}

/**
 * Aggregates per-screen coverage results into a complete summary.
 * `protectedButtons` are excluded from the denominator (`eligibleButtons = totalButtons - protectedButtons`).
 * `neutralCoveredButtons` count as classified alongside `partsCoveredButtons` (`coveredButtons = parts + neutral`).
 *
 * @param {Array<{
 *   screen: string
 *   label?: string
 *   totalButtons: number
 *   protectedButtons?: number
 *   partsCoveredButtons?: number
 *   neutralCoveredButtons?: number
 *   coveredButtons?: number
 *   uncovered: any[]
 *   byPart?: Record<string, number>
 *   byNeutral?: Record<string, number>
 *   byProtected?: Record<string, number>
 * }>} perScreen
 */
export function summarizeCoverage(perScreen) {
  let totalButtons = 0
  let protectedButtons = 0
  let partsCoveredButtons = 0
  let neutralCoveredButtons = 0
  /** @type {Record<string, number>} */
  const byPart = {}
  /** @type {Record<string, number>} */
  const byNeutral = {}
  /** @type {Record<string, number>} */
  const byProtected = {}

  const screens = perScreen.map((item) => {
    const prot = item.protectedButtons ?? 0
    const eligible = Math.max(0, item.totalButtons - prot)
    const partsCov =
      item.partsCoveredButtons !== undefined
        ? item.partsCoveredButtons
        : item.coveredButtons !== undefined
          ? item.coveredButtons - (item.neutralCoveredButtons ?? 0)
          : 0
    const neutralCov = item.neutralCoveredButtons ?? 0
    const covered = partsCov + neutralCov
    const uncoveredCount = Math.max(0, eligible - covered)

    totalButtons += item.totalButtons
    protectedButtons += prot
    partsCoveredButtons += partsCov
    neutralCoveredButtons += neutralCov

    for (const [k, v] of Object.entries(item.byPart || {})) {
      byPart[k] = (byPart[k] ?? 0) + v
    }
    for (const [k, v] of Object.entries(item.byNeutral || {})) {
      byNeutral[k] = (byNeutral[k] ?? 0) + v
    }
    for (const [k, v] of Object.entries(item.byProtected || {})) {
      byProtected[k] = (byProtected[k] ?? 0) + v
    }

    return {
      ...item,
      protectedButtons: prot,
      eligibleButtons: eligible,
      partsCoveredButtons: partsCov,
      neutralCoveredButtons: neutralCov,
      coveredButtons: covered,
      uncoveredButtons: uncoveredCount,
      coveragePercent: pct(covered, eligible),
      partsPercent: pct(partsCov, eligible),
      neutralPercent: pct(neutralCov, eligible),
    }
  })

  const eligibleButtons = Math.max(0, totalButtons - protectedButtons)
  const coveredButtons = partsCoveredButtons + neutralCoveredButtons
  const uncoveredButtons = Math.max(0, eligibleButtons - coveredButtons)

  return {
    totalButtons,
    protectedButtons,
    eligibleButtons,
    partsCoveredButtons,
    neutralCoveredButtons,
    coveredButtons,
    uncoveredButtons,
    coveragePercent: pct(coveredButtons, eligibleButtons),
    partsPercent: pct(partsCoveredButtons, eligibleButtons),
    neutralPercent: pct(neutralCoveredButtons, eligibleButtons),
    byPart,
    byNeutral,
    byProtected,
    screens,
  }
}

/**
 * Runs visible `<button>` coverage measurement against a frontend root and `parts.json`.
 *
 * @param {{
 *   root: string
 *   partsPath: string
 *   screens?: string | string[]
 *   port?: number
 *   out?: string
 *   onProgress?: (msg: string) => void
 * }} options
 */
export async function runCoverage(options) {
  const partsRaw = JSON.parse(readFileSync(resolve(options.partsPath), 'utf8'))
  const selectorGroups = extractCoverageSelectors(partsRaw)
  const screens = resolveScreens(options.screens)
  const server = await startViteServer({ root: options.root, port: options.port })

  let browser = null
  try {
    browser = await chromium.launch({
      headless: true,
      args: ['--disable-gpu-sandbox', '--font-render-hinting=none'],
    })
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      reducedMotion: 'reduce',
      colorScheme: 'dark',
      locale: 'pt-BR',
      timezoneId: 'UTC',
    })
    await installDeterminismInitScript(context)
    const page = await context.newPage()
    page.setDefaultTimeout(60_000)
    page.setDefaultNavigationTimeout(60_000)
    await installEquivalenceMocks(page)

    const perScreen = []

    for (let i = 0; i < screens.length; i += 1) {
      const screen = screens[i]
      options.onProgress?.(`[${i + 1}/${screens.length}] Medindo cobertura na tela "${screen.id}"...`)
      await screen.open(page, server.url)
      await injectControlStyles(page, null)
      await waitForStableDom(page)

      const measured = await page.evaluate((groups) => {
        const doc = globalThis.document
        const win = globalThis.window
        const IGNORED = new Set(['SCRIPT', 'STYLE', 'LINK', 'META', 'TITLE', 'HEAD', 'NOSCRIPT', 'TEMPLATE'])

        function pathFor(el) {
          const segs = []
          let cur = el
          while (cur && cur.nodeType === 1) {
            const parent = cur.parentElement
            let siblingIdx = 0
            if (parent) {
              for (const child of parent.children) {
                if (child === cur) break
                if (!IGNORED.has(child.tagName.toUpperCase())) siblingIdx += 1
              }
            }
            const tag = cur.tagName.toLowerCase()
            const cls = cur.classList && cur.classList.length > 0
              ? `.${Array.from(new Set(Array.from(cur.classList))).sort().join('.')}`
              : ''
            segs.unshift(`${tag}${cls}[${siblingIdx}]`)
            cur = parent
          }
          return segs.join(' > ')
        }

        function safeMatches(el, selector) {
          try {
            return el.matches(selector)
          } catch {
            return false
          }
        }

        function safeClosest(el, selector) {
          try {
            return Boolean(el.closest(selector))
          } catch {
            return false
          }
        }

        const visibleButtons = Array.from(doc.querySelectorAll('button')).filter((btn) => {
          const rect = btn.getBoundingClientRect()
          if (rect.width <= 0 || rect.height <= 0) return false
          const cs = win.getComputedStyle(btn)
          return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0'
        })

        let protectedButtons = 0
        let partsCoveredButtons = 0
        let neutralCoveredButtons = 0
        /** @type {Record<string, number>} */
        const byPart = {}
        /** @type {Record<string, number>} */
        const byNeutral = {}
        /** @type {Record<string, number>} */
        const byProtected = {}
        const uncovered = []

        for (const btn of visibleButtons) {
          // 1. Protected buttons (direct match, inside a protected selector, or inside [data-orin-protected])
          let matchedProtected = null
          for (const entry of groups.protected) {
            if (safeMatches(btn, entry.selector) || safeClosest(btn, entry.selector)) {
              matchedProtected = entry.family
              break
            }
          }
          if (!matchedProtected && safeClosest(btn, '[data-orin-protected]')) {
            matchedProtected = 'data-orin-protected'
          }
          if (matchedProtected) {
            protectedButtons += 1
            byProtected[matchedProtected] = (byProtected[matchedProtected] ?? 0) + 1
            continue
          }

          // 2. Stylable parts
          let matchedPart = null
          for (const entry of groups.parts) {
            if (safeMatches(btn, entry.selector)) {
              matchedPart = entry.part
              break
            }
          }
          if (matchedPart) {
            partsCoveredButtons += 1
            byPart[matchedPart] = (byPart[matchedPart] ?? 0) + 1
            continue
          }

          // 3. Neutral families (count as classified, reported separately from parts)
          let matchedNeutral = null
          for (const entry of groups.neutral) {
            if (safeMatches(btn, entry.selector)) {
              matchedNeutral = entry.family
              break
            }
          }
          if (matchedNeutral) {
            neutralCoveredButtons += 1
            byNeutral[matchedNeutral] = (byNeutral[matchedNeutral] ?? 0) + 1
            continue
          }

          // 4. Unclassified
          const text = (btn.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 60)
          const aria = btn.getAttribute('aria-label') || ''
          const testId = btn.getAttribute('data-testid') || ''
          uncovered.push({
            id: pathFor(btn),
            classes: Array.from(btn.classList).sort(),
            label: aria || text || '(sem texto)',
            testId: testId || null,
          })
        }

        return {
          totalButtons: visibleButtons.length,
          protectedButtons,
          partsCoveredButtons,
          neutralCoveredButtons,
          coveredButtons: partsCoveredButtons + neutralCoveredButtons,
          byPart,
          byNeutral,
          byProtected,
          uncovered,
        }
      }, selectorGroups)

      perScreen.push({
        screen: screen.id,
        label: screen.label,
        ...measured,
      })
    }

    const report = summarizeCoverage(perScreen)
    if (options.out) {
      const outPath = resolve(options.out)
      mkdirSync(dirname(outPath), { recursive: true })
      writeFileSync(outPath, JSON.stringify(report, null, 2))
    }

    await context.close()
    return report
  } finally {
    if (browser) {
      try {
        await browser.close()
      } catch {
        // ignore
      }
    }
    await server.stop()
  }
}

export function formatCoverageReport(report) {
  const lines = [
    `Cobertura total de <button> visiveis (excluindo protegidos do denominador):`,
    `  Classificados: ${report.coveredButtons}/${report.eligibleButtons} (${report.coveragePercent}%)`,
    `    - Pecas:     ${report.partsCoveredButtons}/${report.eligibleButtons} (${report.partsPercent}%)`,
    `    - Neutros:   ${report.neutralCoveredButtons}/${report.eligibleButtons} (${report.neutralPercent}%)`,
    `  Fora do mapa:  ${report.uncoveredButtons}/${report.eligibleButtons}`,
    `  Protegidos:    ${report.protectedButtons} (removidos do denominador; total bruto=${report.totalButtons})`,
    '',
    'Por tela:',
  ]
  for (const s of report.screens) {
    lines.push(
      `  - ${s.screen}: ${s.coveredButtons}/${s.eligibleButtons} (${s.coveragePercent}%) [pecas=${s.partsCoveredButtons}, neutros=${s.neutralCoveredButtons}, protegidos=${s.protectedButtons}, fora=${s.uncovered.length}]`,
    )
    for (const item of s.uncovered) {
      const cls = item.classes.length > 0 ? `.${item.classes.join('.')}` : '(sem classe)'
      lines.push(`      * ${cls} | "${item.label}"${item.testId ? ` [testid=${item.testId}]` : ''} | ${item.id}`)
    }
  }
  return lines.join('\n')
}
