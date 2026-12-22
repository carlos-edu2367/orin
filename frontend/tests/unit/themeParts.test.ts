import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'
import {
  THEME_PART_NAMES,
  THEME_PARTS_CONTRACT,
  type ThemePartsContract,
} from '../../src/features/themes/contract/parts'
import {
  classifyButtons,
  collectCssClasses,
  collectTsxClasses,
  computeMaxPartSpecificity,
  computeSelectorStringSpecificity,
  evaluateButtonExceptionsRatchet,
  extractButtonsFromSource,
  formatSpecificity,
  parseContractSelector,
  validateContractStructure,
  walkProductionFiles,
  type ButtonExceptionsAllowlist,
  type CssSourceInput,
  type ExtractedButton,
} from './support/themePartsAnalyzer'

/** These tests parse the whole frontend source; a busy machine takes far longer than the default timeout. */
const SCAN_TIMEOUT_MS = 120_000
const THIS_DIR = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND_ROOT = path.resolve(THIS_DIR, '../..')
const REPO_ROOT = path.resolve(FRONTEND_ROOT, '..')
const SRC_ROOT = path.join(FRONTEND_ROOT, 'src')

const BACKEND_PARTS_PATH = path.join(REPO_ROOT, 'src/agentos/themes/contract/parts.json')
const FRONTEND_PARTS_PATH = path.join(FRONTEND_ROOT, 'src/features/themes/contract/parts.json')
const EXCEPTIONS_PATH = path.join(THIS_DIR, 'themeParts.exceptions.json')

const EXPECTED_MAX_SPECIFICITY = '0,6,1'
const EXPECTED_BUTTON_METRICS = {
  partButtons: 747,
  neutralButtons: 125,
  protectedButtons: 53,
  missingClassButtons: 49,
  dynamicNoLiteralButtons: 4,
  unmappedClassButtons: 41,
} as const

function loadProductionCssInputs(): CssSourceInput[] {
  const cssFiles = walkProductionFiles(SRC_ROOT, FRONTEND_ROOT, '.css')
  return cssFiles.map((file) => ({
    file,
    content: fs.readFileSync(path.join(FRONTEND_ROOT, file), 'utf-8'),
  }))
}

function loadProductionTsxInputs(): Array<{ file: string; content: string }> {
  const tsxFiles = walkProductionFiles(SRC_ROOT, FRONTEND_ROOT, '.tsx')
  return tsxFiles.map((file) => ({
    file,
    content: fs.readFileSync(path.join(FRONTEND_ROOT, file), 'utf-8'),
  }))
}

describe('theme parts contract guard (Pacote 1C)', () => {
  it('keeps frontend/src/features/themes/contract/parts.json identical to src/agentos/themes/contract/parts.json', () => {
    const backendRaw = fs.readFileSync(BACKEND_PARTS_PATH, 'utf-8').replace(/\r\n/g, '\n')
    const frontendRaw = fs.readFileSync(FRONTEND_PARTS_PATH, 'utf-8').replace(/\r\n/g, '\n')
    expect(frontendRaw).toBe(backendRaw)
  })

  it('has a valid contract structure with all 18 v1 parts, no duplicates, no Tailwind utilities, and no forbidden base selectors', () => {
    const errors = validateContractStructure(THEME_PARTS_CONTRACT)
    expect(errors, `Contract structure errors:\n${errors.join('\n')}`).toEqual([])
  })

  it('verifies every contract selector exists in at least one production TSX and one production CSS file', () => {
    const cssInputs = loadProductionCssInputs()
    const tsxInputs = loadProductionTsxInputs()
    const cssClasses = collectCssClasses(cssInputs)
    const tsxClasses = collectTsxClasses(tsxInputs)

    const missingInCss: string[] = []
    const missingInTsx: string[] = []

    const checkSelector = (owner: string, selector: string) => {
      const parsed = parseContractSelector(selector)
      for (const cls of parsed.allClasses) {
        if (!cssClasses.has(cls)) {
          missingInCss.push(`${owner}: "${selector}" (class .${cls} not found in frontend/src/**/*.css)`)
        }
        if (!tsxClasses.has(cls)) {
          missingInTsx.push(`${owner}: "${selector}" (class .${cls} not found in production TSX)`)
        }
      }
    }

    for (const partName of THEME_PART_NAMES) {
      const def = THEME_PARTS_CONTRACT.parts[partName]
      if (!def) continue
      for (const sel of def.selectors) {
        checkSelector(`parts.${partName}`, sel)
      }
      for (const [variantName, variant] of Object.entries(def.variants ?? {})) {
        for (const sel of variant.selectors) {
          checkSelector(`parts.${partName}.variants.${variantName}`, sel)
        }
      }
    }

    for (const [family, def] of Object.entries(THEME_PARTS_CONTRACT.neutral ?? {})) {
      for (const sel of def.selectors) {
        checkSelector(`neutral.${family}`, sel)
      }
    }

    for (const [family, def] of Object.entries(THEME_PARTS_CONTRACT.protected ?? {})) {
      for (const sel of def.selectors) {
        checkSelector(`protected.${family}`, sel)
      }
    }

    expect(missingInCss, `Selectors missing in CSS:\n${missingInCss.join('\n')}`).toEqual([])
    expect(missingInTsx, `Selectors missing in TSX:\n${missingInTsx.join('\n')}`).toEqual([])
  }, SCAN_TIMEOUT_MS)

  it('proves negative guard cases: unclassified, missing-class, dynamic-no-literal, stale allowlist, and dynamic-with-literal resolution', () => {
    const syntheticContract: ThemePartsContract = {
      ...THEME_PARTS_CONTRACT,
      parts: {
        ...THEME_PARTS_CONTRACT.parts,
        button: {
          selectors: ['.button', '.ghost-button'],
          properties: ['background', 'color', 'radius', 'border', 'shadow', 'frame'],
          variants: {},
          states: { hover: ':hover', disabled: ':disabled' },
          preserved: ['.button--danger', ':disabled'],
        },
        'button-primary': {
          selectors: ['.button--primary'],
          properties: ['background', 'color', 'radius', 'border', 'shadow', 'frame'],
          extends: 'button',
          variants: {},
          states: { hover: ':hover', disabled: ':disabled' },
          preserved: [':disabled'],
        },
      },
    }

    const negativeSource = `
      export function Demo({ dyn, active, primary }: { dyn: string; active: boolean; primary: boolean }) {
        return (
          <div>
            <button className="totally-unknown-btn">Unmapped</button>
            <button>NoClass</button>
            <motion.button className={dyn}>DynOnly</motion.button>
            <button className={\`button \${active ? 'is-active' : ''}\`}>TemplateLit</button>
            <button className={cn('ghost-button', active && 'is-active')}>CnHelper</button>
            <button className={primary ? 'button button--primary' : 'button'}>Ternary</button>
            <button className="disclosure__trigger">NeutralDisclosure</button>
            <button className="button disclosure__trigger">ConflictPartAndNeutral</button>
          </div>
        )
      }
    `

    const extracted = extractButtonsFromSource('src/SyntheticDemo.tsx', negativeSource)
    expect(extracted).toHaveLength(8)

    const classified = classifyButtons(extracted, syntheticContract)
    expect(classified[0].classification).toEqual({ status: 'exception', category: 'unmapped-class' })
    expect(classified[1].classification).toEqual({ status: 'exception', category: 'missing-class' })
    expect(classified[2].classification).toEqual({ status: 'exception', category: 'dynamic-no-literal' })
    expect(classified[3].classification.status).toBe('part')
    if (classified[3].classification.status === 'part') {
      expect(classified[3].classification.part).toBe('button')
    }
    expect(classified[4].classification.status).toBe('part')
    if (classified[4].classification.status === 'part') {
      expect(classified[4].classification.part).toBe('button')
    }
    expect(classified[5].classification.status).toBe('part')
    if (classified[5].classification.status === 'part') {
      expect(classified[5].classification.part).toBe('button-primary')
    }
    expect(classified[6].classification).toEqual({
      status: 'neutral',
      family: 'disclosure-rows',
      matchedSelector: '.disclosure__trigger',
    })
    expect(classified[7].classification.status).toBe('ambiguous')

    // Empty allowlist must fail with 3 regressions and 1 ambiguous entry
    const emptyRatchet = evaluateButtonExceptionsRatchet(classified, {})
    expect(emptyRatchet.regressions).toHaveLength(3)
    expect(emptyRatchet.staleEntries).toHaveLength(0)
    expect(emptyRatchet.ambiguous).toHaveLength(1)

    // Over-permissive allowlist must fail with staleEntries
    const staleRatchet = evaluateButtonExceptionsRatchet(classified, {
      'src/SyntheticDemo.tsx': {
        'unmapped-class': 2,
        'missing-class': 1,
        'dynamic-no-literal': 1,
      },
    })
    expect(staleRatchet.regressions).toHaveLength(0)
    expect(staleRatchet.staleEntries).toHaveLength(1)

    // Invalid contract mutations must fail structure validation (including neutral + part overlap)
    const badContract: ThemePartsContract = {
      ...THEME_PARTS_CONTRACT,
      parts: {
        ...THEME_PARTS_CONTRACT.parts,
        chip: {
          ...THEME_PARTS_CONTRACT.parts.chip,
          selectors: [...THEME_PARTS_CONTRACT.parts.chip.selectors, '.button', '.px-3', '.button--danger'],
        },
      },
      neutral: {
        ...THEME_PARTS_CONTRACT.neutral,
        switches: {
          ...THEME_PARTS_CONTRACT.neutral.switches,
          selectors: [...THEME_PARTS_CONTRACT.neutral.switches.selectors, '.button'],
        },
      },
    }
    const badErrors = validateContractStructure(badContract)
    expect(badErrors.some((e) => e.includes('duplicated'))).toBe(true)
    expect(badErrors.some((e) => e.includes('Tailwind utility'))).toBe(true)
    expect(badErrors.some((e) => e.includes('preserved/states'))).toBe(true)
    expect(
      badErrors.some(
        (e) => e.includes('Neutral selector ".button"') && e.includes('must not also be mapped in part'),
      ),
    ).toBe(true)
  })

  it('classifies every production <button> and <motion.button> with strict ratchet, pinned parts/neutral counts, and >= 90% coverage', () => {
    const allowlist = JSON.parse(
      fs.readFileSync(EXCEPTIONS_PATH, 'utf-8'),
    ) as ButtonExceptionsAllowlist
    const tsxInputs = loadProductionTsxInputs()

    const allButtons: ExtractedButton[] = []
    for (const input of tsxInputs) {
      allButtons.push(...extractButtonsFromSource(input.file, input.content))
    }

    const classified = classifyButtons(allButtons, THEME_PARTS_CONTRACT)
    const { regressions, staleEntries, ambiguous } = evaluateButtonExceptionsRatchet(
      classified,
      allowlist,
    )

    expect(ambiguous, `Ambiguous button classifications:\n${ambiguous.join('\n')}`).toEqual([])
    expect(regressions, `Unclassified button regressions:\n${regressions.join('\n')}`).toEqual([])
    expect(staleEntries, `Stale exception entries:\n${staleEntries.join('\n')}`).toEqual([])

    const partButtons = classified.filter((c) => c.classification.status === 'part').length
    const neutralButtons = classified.filter((c) => c.classification.status === 'neutral').length
    const protectedButtons = classified.filter(
      (c) => c.classification.status === 'protected',
    ).length
    const missingClassButtons = classified.filter(
      (c) => c.classification.status === 'exception' && c.classification.category === 'missing-class',
    ).length
    const dynamicNoLiteralButtons = classified.filter(
      (c) =>
        c.classification.status === 'exception' &&
        c.classification.category === 'dynamic-no-literal',
    ).length
    const unmappedClassButtons = classified.filter(
      (c) =>
        c.classification.status === 'exception' && c.classification.category === 'unmapped-class',
    ).length

    // Metric (b): exact split between themed parts and neutral controls (no target ratio)
    expect(partButtons).toBe(EXPECTED_BUTTON_METRICS.partButtons)
    expect(neutralButtons).toBe(EXPECTED_BUTTON_METRICS.neutralButtons)
    expect(protectedButtons).toBe(EXPECTED_BUTTON_METRICS.protectedButtons)
    expect(missingClassButtons).toBe(EXPECTED_BUTTON_METRICS.missingClassButtons)
    expect(dynamicNoLiteralButtons).toBe(EXPECTED_BUTTON_METRICS.dynamicNoLiteralButtons)
    expect(unmappedClassButtons).toBe(EXPECTED_BUTTON_METRICS.unmappedClassButtons)

    // Metric (a): (parts + neutral) / (total - protected - dynamic-no-literal - missing-class) >= 90%
    const classifiableTotal =
      allButtons.length - protectedButtons - dynamicNoLiteralButtons - missingClassButtons
    expect(classifiableTotal).toBe(partButtons + neutralButtons + unmappedClassButtons)
    const classifiedTotal = partButtons + neutralButtons
    const coverage = classifiableTotal > 0 ? classifiedTotal / classifiableTotal : 0
    // The goal also holds with the buttons the AST cannot classify (no class, or a fully dynamic one) counted as misses
    expect(classifiedTotal / (allButtons.length - protectedButtons)).toBeGreaterThanOrEqual(0.9)
    expect(
      coverage,
      `Expected >= 90% classified button coverage, got ${(coverage * 100).toFixed(2)}% (${classifiedTotal}/${classifiableTotal}; parts=${partButtons}, neutral=${neutralButtons})`,
    ).toBeGreaterThanOrEqual(0.9)
  }, SCAN_TIMEOUT_MS)

  it('computes CSS specificity correctly and pins the current maximum specificity hitting contract parts', () => {
    expect(formatSpecificity(computeSelectorStringSpecificity('.button'))).toBe('0,1,0')
    expect(
      formatSpecificity(computeSelectorStringSpecificity('[data-theme="light"] .chat .button:hover')),
    ).toBe('0,4,0')
    expect(formatSpecificity(computeSelectorStringSpecificity(':where(.a .b) .button'))).toBe('0,1,0')
    expect(
      formatSpecificity(computeSelectorStringSpecificity(':is(#app, .a.b) .button::before')),
    ).toBe('1,1,1')

    const cssInputs = loadProductionCssInputs()
    const result = computeMaxPartSpecificity(cssInputs, THEME_PARTS_CONTRACT)

    expect(
      result.formatted,
      `Max specificity changed to ${result.formatted}. Offenders:\n${result.offenders
        .map((o) => `  ${o.file}:${o.line} [${o.part}] ${o.selector}`)
        .join('\n')}`,
    ).toBe(EXPECTED_MAX_SPECIFICITY)
    expect(result.offenders.length).toBeGreaterThan(0)
  }, SCAN_TIMEOUT_MS)
})
