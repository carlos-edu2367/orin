import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'
import { loadValidScreenCapture, validateScreenPayload, writeJsonAtomic } from '../../scripts/css-equivalence/checkpoint.mjs'
import { StylePool, canonicalJson, sha256Short } from '../../scripts/css-equivalence/hash.mjs'
import { buildElementSegment, shouldIgnoreElement, shouldIncludeProperty } from '../../scripts/css-equivalence/identity.mjs'
import { diffCapturePaths, diffCaptures, matchesException } from '../../scripts/css-equivalence/diff.mjs'
import { compareStaticCssStrings, resolveCssValue } from '../../scripts/css-equivalence/static.mjs'
import {
  extractCoverageSelectors,
  extractPartSelectors,
  formatCoverageReport,
  summarizeCoverage,
} from '../../scripts/css-equivalence/coverage.mjs'
import { getMatrixCombinations } from '../../scripts/css-equivalence/matrix.mjs'

describe('css-equivalence hash & StylePool', () => {
  it('deduplicates identical style maps regardless of key order', () => {
    const pool = new StylePool()
    const h1 = pool.intern({ color: 'rgb(255, 255, 255)', 'border-radius': '8px' })
    const h2 = pool.intern({ 'border-radius': '8px', color: 'rgb(255, 255, 255)' })
    const h3 = pool.intern({ 'border-radius': '9px', color: 'rgb(255, 255, 255)' })

    expect(h1).toBe(h2)
    expect(h1).not.toBe(h3)
    expect(pool.size).toBe(2)
    expect(canonicalJson({ b: 1, a: 2 })).toBe('{"a":2,"b":1}')
    expect(sha256Short('abc')).toHaveLength(16)
  })
})

describe('css-equivalence identity', () => {
  it('builds stable structural segment from tag, sorted classes and sibling index, ignoring data-* attributes', () => {
    const seg1 = buildElementSegment('button', ['btn-primary', 'btn', 'btn'], 0)
    const seg2 = buildElementSegment('BUTTON', ['btn', 'btn-primary'], 0)
    expect(seg1).toBe('button.btn.btn-primary[0]')
    expect(seg2).toBe(seg1)
  })

  it('ignores tool freeze/inject style tags and custom properties', () => {
    expect(shouldIgnoreElement('STYLE', 'orin-equiv-freeze')).toBe(true)
    expect(shouldIgnoreElement('STYLE', 'orin-equiv-inject')).toBe(true)
    expect(shouldIgnoreElement('SCRIPT', '')).toBe(true)
    expect(shouldIgnoreElement('DIV', 'root')).toBe(false)

    expect(shouldIncludeProperty('--orin-r-8')).toBe(false)
    expect(shouldIncludeProperty('border-radius')).toBe(true)
    expect(shouldIncludeProperty('background-color')).toBe(true)
  })
})

describe('css-equivalence matrix', () => {
  it('keeps the extra set separate and covering desktop, contrast, bar messages, motion and state trees', () => {
    const extra = getMatrixCombinations({ set: 'extra' })
    expect(extra).toHaveLength(16)
    expect(new Set(extra.map((c) => c.id)).size).toBe(16)
    const defaultIds = new Set(getMatrixCombinations().map((c) => c.id))
    expect(extra.filter((c) => defaultIds.has(c.id))).toEqual([])
    for (const theme of ['dark', 'light']) {
      const own = extra.filter((c) => c.resolvedTheme === theme)
      expect(own.some((c) => c.desktop)).toBe(true)
      expect(own.some((c) => c.contrast === 'enhanced')).toBe(true)
      expect(own.some((c) => c.messageStyle === 'bar')).toBe(true)
      expect(own.some((c) => c.motion)).toBe(true)
      expect(own.map((c) => c.interactiveState).filter(Boolean)).toEqual(['hover-tree', 'active-tree', 'focus-within-tree'])
    }
  })

  it('covers 5 themes x 6 accents, system light/dark, 3 glass levels, ambient off, 900px, hover and focus-visible', () => {
    const full = getMatrixCombinations({ quick: false })
    const quick = getMatrixCombinations({ quick: true })

    // 30 theme x accent + 2 system + 4 glass (subtle/vivid x dark/light) + 2 ambient off + 2 width 900 + 4 interactive states
    expect(full.length).toBe(44)
    expect(quick.length).toBeLessThan(full.length)

    const ids = new Set(full.map((item) => item.id))
    expect(ids.size).toBe(full.length)

    for (const theme of ['dark', 'carbon', 'midnight', 'forest', 'light']) {
      for (const accent of ['violet', 'sapphire', 'emerald', 'amber', 'rose', 'mono']) {
        expect(ids.has(`${theme}__${accent}__glass-standard__ambient-on__w1440`)).toBe(true)
      }
    }
    expect(ids.has('system-dark__violet__glass-standard__ambient-on__w1440')).toBe(true)
    expect(ids.has('system-light__violet__glass-standard__ambient-on__w1440')).toBe(true)
    expect(ids.has('dark__violet__glass-subtle__ambient-on__w1440')).toBe(true)
    expect(ids.has('dark__violet__glass-vivid__ambient-on__w1440')).toBe(true)
    expect(ids.has('light__violet__glass-subtle__ambient-on__w1440')).toBe(true)
    expect(ids.has('light__violet__glass-vivid__ambient-on__w1440')).toBe(true)
    expect(ids.has('dark__violet__glass-standard__ambient-off__w1440')).toBe(true)
    expect(ids.has('light__violet__glass-standard__ambient-off__w1440')).toBe(true)
    expect(ids.has('dark__violet__glass-standard__ambient-on__w900')).toBe(true)
    expect(ids.has('light__violet__glass-standard__ambient-on__w900')).toBe(true)
    expect(ids.has('dark__violet__state-hover__w1440')).toBe(true)
    expect(ids.has('dark__violet__state-focus-visible__w1440')).toBe(true)
    expect(ids.has('light__violet__state-hover__w1440')).toBe(true)
    expect(ids.has('light__violet__state-focus-visible__w1440')).toBe(true)
  })
})

describe('css-equivalence diff', () => {
  function makeCapture(overrides: {
    screenId?: string
    comboId?: string
    elements?: Array<{ id: string; style: Record<string, string>; pseudos?: Record<string, Record<string, string>> }>
  } = {}) {
    const pool = new StylePool()
    const screenId = overrides.screenId ?? 'home'
    const comboId = overrides.comboId ?? 'dark__violet__glass-standard__ambient-on__w1440'
    const elements = (overrides.elements ?? [
      { id: 'html[0] > body[0] > button.primary[0]', style: { color: 'rgb(255, 255, 255)', 'border-radius': '8px' } },
    ]).map((el) => ({
      id: el.id,
      style: pool.intern(el.style),
      ...(el.pseudos
        ? {
            pseudos: Object.fromEntries(
              Object.entries(el.pseudos).map(([pseudo, map]) => [pseudo, pool.intern(map)]),
            ),
          }
        : {}),
    }))

    return {
      version: 1,
      screens: {
        [screenId]: {
          styles: pool.toJSON(),
          combinations: {
            [comboId]: { elements },
          },
        },
      },
    }
  }

  it('reports zero differences for identical captures', () => {
    const base = makeCapture()
    const curr = makeCapture()
    const result = diffCaptures(base, curr)
    expect(result.hasUnallowedDiffs).toBe(false)
    expect(result.styleDiffs).toHaveLength(0)
    expect(result.structuralDiffs).toHaveLength(0)
    expect(result.screenDiffs).toHaveLength(0)
  })

  it('detects 1px border-radius, color, box-shadow and pseudo-element diffs', () => {
    const base = makeCapture({
      elements: [
        {
          id: 'html[0] > body[0] > button.primary[0]',
          style: { color: 'rgb(255, 255, 255)', 'border-radius': '8px', 'box-shadow': 'none' },
          pseudos: { '::before': { content: '""', opacity: '0.5' } },
        },
      ],
    })
    const curr = makeCapture({
      elements: [
        {
          id: 'html[0] > body[0] > button.primary[0]',
          style: { color: 'rgb(250, 250, 250)', 'border-radius': '9px', 'box-shadow': 'rgba(0, 0, 0, 0.2) 0px 2px 4px 0px' },
          pseudos: { '::before': { content: '""', opacity: '0.8' } },
        },
      ],
    })

    const result = diffCaptures(base, curr)
    expect(result.hasUnallowedDiffs).toBe(true)
    expect(result.styleDiffs).toHaveLength(4)
    expect(result.styleDiffs.map((d) => `${d.pseudo ?? 'element'}:${d.property}`).sort()).toEqual([
      '::before:opacity',
      'element:border-radius',
      'element:box-shadow',
      'element:color',
    ])
  })

  it('fails when a screen exists only on one side or DOM structure diverges', () => {
    const base = makeCapture({ screenId: 'home' })
    const extraScreen = {
      ...makeCapture({ screenId: 'home' }),
      screens: {
        ...makeCapture({ screenId: 'home' }).screens,
        ...makeCapture({ screenId: 'pulse' }).screens,
      },
    }
    const screenResult = diffCaptures(base, extraScreen)
    expect(screenResult.hasUnallowedDiffs).toBe(true)
    expect(screenResult.screenDiffs).toHaveLength(1)

    const domChanged = makeCapture({
      elements: [
        { id: 'html[0] > body[0] > button.primary[0]', style: { color: 'rgb(255, 255, 255)', 'border-radius': '8px' } },
        { id: 'html[0] > body[0] > span.extra[0]', style: { color: 'rgb(0, 0, 0)' } },
      ],
    })
    const domResult = diffCaptures(base, domChanged)
    expect(domResult.hasUnallowedDiffs).toBe(true)
    expect(domResult.structuralDiffs.map((d) => d.kind)).toEqual([
      'element_count_mismatch',
      'element_added',
    ])
  })

  it('rejects a capture whose element points to a missing style instead of comparing it as empty', () => {
    const base = makeCapture()
    const broken = makeCapture()
    const screen = broken.screens.home as { styles: Record<string, unknown> }
    screen.styles = {}
    expect(() => diffCaptures(base, broken)).toThrow(/missing style/)
  })

  it('compares capture directories screen by screen, including one interrupted before its manifest', () => {
    const root = mkdtempSync(join(tmpdir(), 'orin-equiv-diff-'))
    const save = (name: string, captures: Array<{ screens: Record<string, unknown> }>, withManifest: boolean) => {
      const dir = join(root, name)
      mkdirSync(join(dir, 'screens'), { recursive: true })
      const screens = Object.assign({}, ...captures.map((c) => c.screens)) as Record<string, unknown>
      for (const [id, screen] of Object.entries(screens)) writeFileSync(join(dir, 'screens', `${id}.json`), JSON.stringify(screen))
      if (withManifest) writeFileSync(join(dir, 'manifest.json'), JSON.stringify({ version: 1, screenIds: Object.keys(screens) }))
      return dir
    }
    try {
      const changed = makeCapture({
        screenId: 'pulse',
        elements: [{ id: 'html[0] > body[0] > button.primary[0]', style: { color: 'rgb(1, 2, 3)', 'border-radius': '8px' } }],
      })
      const base = save('base', [makeCapture({ screenId: 'home' }), makeCapture({ screenId: 'pulse' })], true)
      const partial = save('partial', [makeCapture({ screenId: 'home' })], false)
      const full = save('full', [makeCapture({ screenId: 'home' }), changed], false)

      expect(diffCapturePaths(base, partial, [], ['home']).hasUnallowedDiffs).toBe(false)
      expect(diffCapturePaths(base, partial).screenDiffs).toEqual([{ screen: 'pulse', kind: 'missing_in_current' }])
      expect(() => diffCapturePaths(base, partial, [], ['home', 'pulse'])).toThrow(/pulse/)

      const result = diffCapturePaths(base, full)
      expect(result.summary.comparedScreens).toBe(2)
      expect(result.styleDiffs.map((d) => `${d.screen}:${d.property}`)).toEqual(['pulse:color'])
    } finally {
      rmSync(root, { recursive: true, force: true })
    }
  })

  it('filters explicitly allowed exceptions', () => {
    const base = makeCapture()
    const curr = makeCapture({
      elements: [
        { id: 'html[0] > body[0] > button.primary[0]', style: { color: 'rgb(255, 255, 255)', 'border-radius': '9px' } },
      ],
    })
    const allow = [{ screen: 'home', property: 'border-radius', before: '8px', after: '9px', reason: 'approved' }]
    expect(matchesException(allow[0], {
      screen: 'home',
      combination: 'dark__violet__glass-standard__ambient-on__w1440',
      element: 'html[0] > body[0] > button.primary[0]',
      pseudo: null,
      property: 'border-radius',
      before: '8px',
      after: '9px',
    })).toBe(true)

    const result = diffCaptures(base, curr, allow)
    expect(result.hasUnallowedDiffs).toBe(false)
    expect(result.allowedDiffs).toHaveLength(1)
    expect(result.styleDiffs).toHaveLength(0)
  })
})

describe('css-equivalence static comparator', () => {
  it('resolves nested var() chains and proves literal -> token equivalence', () => {
    expect(resolveCssValue('var(--a, var(--b, 8px))', new Map([['--b', '10px']]))).toBe('10px')
    expect(resolveCssValue('var(--missing, 8px)', new Map())).toBe('8px')
    expect(resolveCssValue('1px solid var(--border)', new Map([['--border', '#222']]))).toBe('1px solid #222')

    const baseCss = `
      :root { --bg: #111111; }
      [data-theme="light"] { --bg: #ffffff; }
      .card { background: var(--bg); border-radius: 8px; border: 1px solid #333333; }
    `
    const equivCss = `
      :root { --bg: #111111; --orin-r-8: 8px; --orin-border-w: 1px; --orin-card-border: #333333; }
      [data-theme="light"] { --bg: #ffffff; }
      .card { background: var(--orin-part-card-bg, var(--bg)); border-radius: var(--orin-part-card-radius, var(--orin-r-8)); border: var(--orin-border-w) solid var(--orin-card-border); }
    `
    const brokenCss = `
      :root { --bg: #111111; --orin-r-8: 9px; --orin-border-w: 1px; --orin-card-border: #333333; }
      [data-theme="light"] { --bg: #ffffff; }
      .card { background: var(--orin-part-card-bg, var(--bg)); border-radius: var(--orin-part-card-radius, var(--orin-r-8)); border: var(--orin-border-w) solid var(--orin-card-border); }
    `

    const ok = compareStaticCssStrings(baseCss, equivCss)
    expect(ok.diffs).toHaveLength(0)

    const bad = compareStaticCssStrings(baseCss, brokenCss)
    expect(bad.diffs.length).toBeGreaterThan(0)
    expect(bad.diffs[0].property).toBe('border-radius')
    expect(bad.diffs[0].before).toBe('8px')
    expect(bad.diffs[0].after).toBe('9px')
  })
})

describe('css-equivalence coverage helpers', () => {
  it('parses parts.json v1 format and summarizes per-screen and total coverage', () => {
    const selectors = extractPartSelectors({
      version: 1,
      parts: {
        button: { selectors: ['.button', '.ghost-button'] },
        'button-primary': { selectors: ['.button--primary'] },
      },
    })
    expect(selectors).toEqual([
      { part: 'button', selector: '.button' },
      { part: 'button', selector: '.ghost-button' },
      { part: 'button-primary', selector: '.button--primary' },
    ])

    const summary = summarizeCoverage([
      {
        screen: 'home',
        totalButtons: 10,
        coveredButtons: 9,
        uncovered: [{ id: 'button.raw[0]', classes: ['raw'], label: 'Raw' }],
        byPart: { button: 7, 'button-primary': 2 },
      },
      {
        screen: 'chat',
        totalButtons: 10,
        coveredButtons: 10,
        uncovered: [],
        byPart: { button: 10 },
      },
    ])

    expect(summary.totalButtons).toBe(20)
    expect(summary.coveredButtons).toBe(19)
    expect(summary.coveragePercent).toBe(95)
  })

  it('extracts neutral and protected families, counts neutral as classified separately, and excludes protected from denominator', () => {
    const groups = extractCoverageSelectors({
      version: 1,
      parts: {
        button: {
          selectors: ['.button'],
          variants: { alt: { selectors: ['.button--alt'] } },
        },
      },
      neutral: {
        'inline-links': { selectors: ['.inline-action'], reason: 'Neutral inline button' },
      },
      protected: {
        'approval-cards': { selectors: ['.approval-card', '.approval-card__submit'], reason: 'Protected' },
      },
    })

    expect(groups.parts).toEqual([
      { part: 'button', selector: '.button' },
      { part: 'button', selector: '.button--alt' },
    ])
    expect(groups.neutral).toEqual([{ family: 'inline-links', selector: '.inline-action' }])
    expect(groups.protected).toEqual([
      { family: 'approval-cards', selector: '.approval-card' },
      { family: 'approval-cards', selector: '.approval-card__submit' },
    ])

    const summary = summarizeCoverage([
      {
        screen: 'chat-approvals',
        totalButtons: 15,
        protectedButtons: 5,
        partsCoveredButtons: 7,
        neutralCoveredButtons: 2,
        uncovered: [{ id: 'button.raw[0]', classes: ['raw'], label: 'Raw' }],
        byPart: { button: 7 },
        byNeutral: { 'inline-links': 2 },
        byProtected: { 'approval-cards': 5 },
      },
    ])

    expect(summary.totalButtons).toBe(15)
    expect(summary.protectedButtons).toBe(5)
    expect(summary.eligibleButtons).toBe(10)
    expect(summary.partsCoveredButtons).toBe(7)
    expect(summary.neutralCoveredButtons).toBe(2)
    expect(summary.coveredButtons).toBe(9)
    expect(summary.uncoveredButtons).toBe(1)
    expect(summary.coveragePercent).toBe(90)
    expect(summary.partsPercent).toBe(70)
    expect(summary.neutralPercent).toBe(20)

    const formatted = formatCoverageReport(summary)
    expect(formatted).toContain('Classificados: 9/10 (90%)')
    expect(formatted).toContain('Pecas:     7/10 (70%)')
    expect(formatted).toContain('Neutros:   2/10 (20%)')
    expect(formatted).toContain('Protegidos:    5')
  })
})

describe('css-equivalence checkpoint & resume', () => {
  it('writes JSON atomically and validates complete vs corrupted screen captures', () => {
    const dir = mkdtempSync(join(tmpdir(), 'orin-equiv-ckpt-'))
    try {
      const target = join(dir, 'screens', 'home.json')
      const validPayload = {
        id: 'home',
        label: 'Home',
        path: '/',
        styles: {
          h1: { color: 'rgb(255, 255, 255)' },
          h2: { content: '""', color: 'rgb(0, 0, 0)' },
        },
        combinations: {
          c1: { elements: [{ id: 'html[0]', style: 'h1', pseudos: { '::before': 'h2' } }] },
          c2: { elements: [{ id: 'html[0]', style: 'h1' }] },
        },
      }

      writeJsonAtomic(target, validPayload)
      const ok = loadValidScreenCapture(target, 'home', ['c1', 'c2'])
      expect(ok).toEqual({
        valid: true,
        stats: {
          combinations: 2,
          elementsCaptured: 2,
          pseudosCaptured: 1,
          uniqueStyles: 2,
        },
      })

      // Missing combination fails
      const missingCombo = validateScreenPayload(validPayload, 'home', ['c1', 'c2', 'c3'])
      expect(missingCombo.valid).toBe(false)

      // Dangling style hash fails
      const badHash = validateScreenPayload(
        {
          ...validPayload,
          combinations: {
            ...validPayload.combinations,
            c2: { elements: [{ id: 'html[0]', style: 'missing-hash' }] },
          },
        },
        'home',
        ['c1', 'c2'],
      )
      expect(badHash.valid).toBe(false)

      // Truncated/invalid JSON fails
      writeFileSync(target, '{"id":"home","combinations":', 'utf8')
      const corrupted = loadValidScreenCapture(target, 'home', ['c1', 'c2'])
      expect(corrupted.valid).toBe(false)
    } finally {
      rmSync(dir, { recursive: true, force: true })
    }
  })
})
