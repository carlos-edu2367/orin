#!/usr/bin/env node
/**
 * Browser verification suite for Pacote 1A:
 * 1. Proves in-place HTML attribute switching matches full page reload with localStorage.
 * 2. Proves adding `data-orin-protected` on existing elements produces zero diffs.
 * 3. Proves sensitivity to:
 *    - 1px border-radius change
 *    - color shade change
 *    - box-shadow change
 *    - :hover-only rule change
 *
 * Usage:
 *   node tests/equivalence/verify-browser-criteria.mjs --root <frontend> [--port N]
 */
import assert from 'node:assert/strict'
import console from 'node:console'
import process from 'node:process'
import { chromium } from '@playwright/test'
import {
  applyCombinationSmart,
  captureFullDomSnapshot,
  captureInteractiveStateSnapshot,
  injectControlStyles,
  installDeterminismInitScript,
  waitForStableDom,
} from '../../scripts/css-equivalence/collector.mjs'
import { diffCaptures } from '../../scripts/css-equivalence/diff.mjs'
import { StylePool } from '../../scripts/css-equivalence/hash.mjs'
import { orderByReactBucket } from '../../scripts/css-equivalence/matrix.mjs'
import { installEquivalenceMocks } from '../../scripts/css-equivalence/mocks.mjs'
import { resolveScreens } from '../../scripts/css-equivalence/screens.mjs'
import { startViteServer } from '../../scripts/css-equivalence/server.mjs'

function parseArg(name, fallback = null) {
  const idx = process.argv.indexOf(name)
  if (idx === -1 || idx + 1 >= process.argv.length) return fallback
  return process.argv[idx + 1]
}

async function verifyAttributesVsReload(browser, baseUrl) {
  const testCombos = orderByReactBucket([
    {
      id: 'forest__rose__glass-subtle__ambient-on__w1440',
      themePreference: 'forest',
      resolvedTheme: 'forest',
      accent: 'rose',
      glass: 'subtle',
      ambient: 'on',
      width: 1440,
      height: 900,
      colorScheme: null,
      interactiveState: null,
    },
    {
      id: 'carbon__amber__glass-vivid__ambient-on__w1440',
      themePreference: 'carbon',
      resolvedTheme: 'carbon',
      accent: 'amber',
      glass: 'vivid',
      ambient: 'on',
      width: 1440,
      height: 900,
      colorScheme: null,
      interactiveState: null,
    },
    {
      id: 'light__emerald__glass-vivid__ambient-on__w1440',
      themePreference: 'light',
      resolvedTheme: 'light',
      accent: 'emerald',
      glass: 'vivid',
      ambient: 'on',
      width: 1440,
      height: 900,
      colorScheme: null,
      interactiveState: null,
    },
    {
      id: 'system-light__violet__glass-standard__ambient-on__w1440',
      themePreference: 'system',
      resolvedTheme: 'light',
      accent: 'violet',
      glass: 'standard',
      ambient: 'on',
      width: 1440,
      height: 900,
      colorScheme: 'light',
      interactiveState: null,
    },
    {
      id: 'light__emerald__glass-vivid__ambient-off__w1440',
      themePreference: 'light',
      resolvedTheme: 'light',
      accent: 'emerald',
      glass: 'vivid',
      ambient: 'off',
      width: 1440,
      height: 900,
      colorScheme: null,
      interactiveState: null,
    },
  ])

  const [homeScreen] = resolveScreens('home')

  // Capture A: mount once in default dark/violet, switch attributes in-place within each React bucket
  const poolInPlace = new StylePool()
  const inPlaceCombos = {}
  const ctxA = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    reducedMotion: 'reduce',
    colorScheme: 'dark',
    locale: 'pt-BR',
    timezoneId: 'UTC',
  })
  try {
    await installDeterminismInitScript(ctxA)
    const pageA = await ctxA.newPage()
    pageA.setDefaultTimeout(60_000)
    await installEquivalenceMocks(pageA)
    await homeScreen.open(pageA, baseUrl)
    await injectControlStyles(pageA, null)
    await waitForStableDom(pageA)
    const stateA = { width: 1440, height: 900, colorScheme: 'dark', reactBucket: 'dark:on' }
    for (const combo of testCombos) {
      await applyCombinationSmart({
        page: pageA,
        combo,
        currentState: stateA,
        screen: homeScreen,
        baseUrl,
        injectCss: null,
      })
      inPlaceCombos[combo.id] = await captureFullDomSnapshot(pageA, poolInPlace)
    }
  } finally {
    await ctxA.close()
  }

  // Capture B: full page reload with localStorage pre-populated for each combo (reusing HTTP cache)
  const poolReload = new StylePool()
  const reloadCombos = {}
  const ctxB = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    reducedMotion: 'reduce',
    colorScheme: 'dark',
    locale: 'pt-BR',
    timezoneId: 'UTC',
  })
  try {
    await installDeterminismInitScript(ctxB)
    const pageB = await ctxB.newPage()
    pageB.setDefaultTimeout(60_000)
    await installEquivalenceMocks(pageB)
    // Prime origin once so we can set localStorage before each full navigation reload
    await homeScreen.open(pageB, baseUrl)
    for (const combo of testCombos) {
      await pageB.emulateMedia({ reducedMotion: 'reduce', colorScheme: combo.colorScheme ?? 'dark' })
      await pageB.setViewportSize({ width: combo.width, height: combo.height })
      await pageB.evaluate((c) => {
        globalThis.localStorage.setItem('orin.theme.mode', c.themePreference)
        globalThis.localStorage.setItem('orin.theme.accent', c.accent)
        globalThis.localStorage.setItem('orin.theme.glassIntensity', c.glass)
        globalThis.localStorage.setItem('orin.theme.ambient', c.ambient)
        globalThis.localStorage.setItem('orin.theme.reduceMotion', 'true')
      }, combo)
      await homeScreen.open(pageB, baseUrl)
      await injectControlStyles(pageB, null)
      await waitForStableDom(pageB)
      reloadCombos[combo.id] = await captureFullDomSnapshot(pageB, poolReload)
    }
  } finally {
    await ctxB.close()
  }

  const capInPlace = {
    version: 1,
    screens: { home: { styles: poolInPlace.toJSON(), combinations: inPlaceCombos } },
  }
  const capReload = {
    version: 1,
    screens: { home: { styles: poolReload.toJSON(), combinations: reloadCombos } },
  }
  const diff = diffCaptures(capReload, capInPlace)
  if (diff.hasUnallowedDiffs) {
    const byCombo = {}
    for (const d of diff.styleDiffs) {
      byCombo[d.combination] = (byCombo[d.combination] || 0) + 1
    }
    console.error('DIFF SUMMARY:', JSON.stringify(diff.summary), 'BY COMBO:', JSON.stringify(byCombo))
    console.error('UNIQUE ELEMENTS:', Array.from(new Set(diff.styleDiffs.map((d) => `${d.combination} | ${d.element}`))).slice(0, 20))
  }
  assert.equal(
    diff.hasUnallowedDiffs,
    false,
    `Attribute switch vs full reload diverged:\n${JSON.stringify(diff.styleDiffs.slice(0, 10), null, 2)}`,
  )
  return {
    combinationsChecked: testCombos.length,
    elementsCompared: diff.summary.comparedElements,
    styleDiffs: diff.summary.styleDiffs,
    structuralDiffs: diff.summary.structuralDiffs,
  }
}

async function verifyDataOrinProtectedIgnored(browser, baseUrl) {
  const [homeScreen] = resolveScreens('home')
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    reducedMotion: 'reduce',
    colorScheme: 'dark',
    locale: 'pt-BR',
    timezoneId: 'UTC',
  })
  try {
    await installDeterminismInitScript(ctx)
    const page = await ctx.newPage()
    await installEquivalenceMocks(page)
    await homeScreen.open(page, baseUrl)
    await injectControlStyles(page, null)
    await waitForStableDom(page)

    const poolBefore = new StylePool()
    const snapBefore = await captureFullDomSnapshot(page, poolBefore)

    const taggedCount = await page.evaluate(() => {
      const buttons = globalThis.document.querySelectorAll('button')
      for (const btn of buttons) {
        btn.setAttribute('data-orin-protected', '')
      }
      return buttons.length
    })

    const poolAfter = new StylePool()
    const snapAfter = await captureFullDomSnapshot(page, poolAfter)

    const diff = diffCaptures(
      { version: 1, screens: { home: { styles: poolBefore.toJSON(), combinations: { base: snapBefore } } } },
      { version: 1, screens: { home: { styles: poolAfter.toJSON(), combinations: { base: snapAfter } } } },
    )
    assert.equal(diff.hasUnallowedDiffs, false, 'Adding data-orin-protected must not cause any diff')
    return { taggedButtons: taggedCount, diffs: diff.summary.styleDiffs + diff.summary.structuralDiffs }
  } finally {
    await ctx.close()
  }
}

async function verifySensitivity(browser, baseUrl) {
  const [homeScreen] = resolveScreens('home')
  const ctx = await browser.newContext({
    viewport: { width: 1440, height: 900 },
    reducedMotion: 'reduce',
    colorScheme: 'dark',
    locale: 'pt-BR',
    timezoneId: 'UTC',
  })
  try {
    await installDeterminismInitScript(ctx)
    const page = await ctx.newPage()
    await installEquivalenceMocks(page)
    const cdp = await ctx.newCDPSession(page)
    await cdp.send('DOM.enable')
    await cdp.send('CSS.enable')

    await homeScreen.open(page, baseUrl)
    await injectControlStyles(page, null)
    await waitForStableDom(page)
    await cdp.send('DOM.getDocument', { depth: 0 })

    const basePool = new StylePool()
    const baseFull = await captureFullDomSnapshot(page, basePool)
    const baseHover = await captureInteractiveStateSnapshot(page, cdp, 'hover', basePool)

    const baseCapture = {
      version: 1,
      screens: {
        home: {
          styles: basePool.toJSON(),
          combinations: {
            base: baseFull,
            hover: baseHover,
          },
        },
      },
    }

    // Read a real button's current border-radius so we mutate it by +1px precisely
    const radiusProbe = await page.evaluate(() => {
      const btn = globalThis.document.querySelector('button')
      if (!btn) return 8
      const r = Number.parseFloat(globalThis.window.getComputedStyle(btn).borderTopLeftRadius) || 0
      return Math.round(r)
    })

    const cases = [
      {
        name: 'border_radius_1px',
        css: `button { border-radius: ${radiusProbe + 1}px !important; }`,
        expectedProps: ['border-top-left-radius', 'border-top-right-radius', 'border-bottom-left-radius', 'border-bottom-right-radius'],
        mode: 'base',
      },
      {
        name: 'color_shade',
        css: 'body { color: rgb(231, 232, 237) !important; }',
        expectedProps: ['color'],
        mode: 'base',
      },
      {
        name: 'box_shadow',
        css: 'button { box-shadow: 0 2px 6px rgba(0, 0, 0, 0.35) !important; }',
        expectedProps: ['box-shadow'],
        mode: 'base',
      },
      {
        name: 'hover_only_rule',
        css: 'button:hover { outline: 2px solid rgb(124, 58, 237) !important; }',
        expectedProps: ['outline-color', 'outline-style', 'outline-width'],
        mode: 'hover',
      },
    ]

    const results = []
    for (const tc of cases) {
      await page.evaluate((cssText) => {
        const doc = globalThis.document
        let el = doc.getElementById('orin-equiv-inject')
        if (!el) {
          el = doc.createElement('style')
          el.id = 'orin-equiv-inject'
          doc.head.appendChild(el)
        }
        el.textContent = cssText
        void doc.documentElement.offsetHeight
      }, tc.css)

      const mutPool = new StylePool()
      const mutFull = await captureFullDomSnapshot(page, mutPool)
      const mutHover = await captureInteractiveStateSnapshot(page, cdp, 'hover', mutPool)
      const mutCapture = {
        version: 1,
        screens: {
          home: {
            styles: mutPool.toJSON(),
            combinations: {
              base: mutFull,
              hover: mutHover,
            },
          },
        },
      }

      const diff = diffCaptures(baseCapture, mutCapture)
      const matching = diff.styleDiffs.filter(
        (d) => d.combination === tc.mode && tc.expectedProps.includes(d.property),
      )

      // For hover-only rule, ensure base (non-hover) has 0 outline diffs while hover detects them
      const baseOutlineLeaks =
        tc.name === 'hover_only_rule'
          ? diff.styleDiffs.filter((d) => d.combination === 'base' && tc.expectedProps.includes(d.property)).length
          : 0

      assert.ok(matching.length > 0, `Sensitivity case "${tc.name}" was NOT detected!`)
      if (tc.name === 'hover_only_rule') {
        assert.equal(baseOutlineLeaks, 0, 'Hover-only rule should not trigger diffs in rest state')
      }

      results.push({
        case: tc.name,
        mode: tc.mode,
        detectedDiffCount: matching.length,
        totalStyleDiffs: diff.styleDiffs.length,
        sample: matching[0]
          ? {
              element: matching[0].element,
              property: matching[0].property,
              before: matching[0].before,
              after: matching[0].after,
            }
          : null,
      })

      // Clean up injected mutation before next case
      await page.evaluate(() => {
        const el = globalThis.document.getElementById('orin-equiv-inject')
        if (el) el.remove()
      })
    }

    return results
  } finally {
    await ctx.close()
  }
}

async function main() {
  const root = parseArg('--root')
  if (!root) {
    console.error('Uso: node tests/equivalence/verify-browser-criteria.mjs --root <frontend> [--port N]')
    process.exit(2)
  }
  const portArg = parseArg('--port')
  const port = portArg ? Number(portArg) : undefined

  const server = await startViteServer({ root, port })
  let browser = null
  try {
    browser = await chromium.launch({
      headless: true,
      args: ['--disable-gpu-sandbox', '--font-render-hinting=none'],
    })

    console.log('1/3 Verificando troca de atributos in-place vs reload completo com localStorage...')
    const attrVsReload = await verifyAttributesVsReload(browser, server.url)
    console.log('    OK:', JSON.stringify(attrVsReload))

    console.log('2/3 Verificando que data-orin-protected nao altera identidade nem gera diff...')
    const protectedCheck = await verifyDataOrinProtectedIgnored(browser, server.url)
    console.log('    OK:', JSON.stringify(protectedCheck))

    console.log('3/3 Verificando sensibilidade (1px border-radius, tom de cor, box-shadow, regra :hover)...')
    const sensitivity = await verifySensitivity(browser, server.url)
    for (const item of sensitivity) {
      console.log('    OK:', JSON.stringify(item))
    }

    console.log('\nTodos os criterios de navegador passaram com sucesso.')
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

main().catch((err) => {
  console.error(err instanceof Error ? err.stack || err.message : String(err))
  process.exit(1)
})
