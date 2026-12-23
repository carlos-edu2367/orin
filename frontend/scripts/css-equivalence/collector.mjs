import { existsSync, mkdirSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { clearTimeout, setTimeout } from 'node:timers'
import { chromium } from '@playwright/test'
import { loadValidScreenCapture, writeJsonAtomic } from './checkpoint.mjs'
import { StylePool } from './hash.mjs'
import { FIXED_EPOCH_MS, installEquivalenceMocks } from './mocks.mjs'
import { getMatrixCombinations, getReactBucket, orderByReactBucket } from './matrix.mjs'
import { resolveScreens } from './screens.mjs'
import { startViteServer } from './server.mjs'

export const FREEZE_STYLE_CSS = `
*, *::before, *::after {
  animation: none !important;
  animation-duration: 0s !important;
  animation-delay: 0s !important;
  transition: none !important;
  transition-duration: 0s !important;
  transition-delay: 0s !important;
  scroll-behavior: auto !important;
  caret-color: transparent !important;
}
`

export const INTERACTIVE_SELECTOR = [
  'button',
  'a[href]',
  'input',
  'select',
  'textarea',
  'summary',
  '[role="button"]',
  '[role="tab"]',
  '[role="menuitem"]',
  '[role="switch"]',
  '[role="checkbox"]',
  '[role="radio"]',
  '[tabindex]:not([tabindex="-1"])',
].join(', ')

/**
 * Installs deterministic clock, seeded Math.random, and initial localStorage before app scripts execute.
 * @param {import('@playwright/test').BrowserContext} context
 * @param {{ themePreference?: string; accent?: string; glass?: string; ambient?: string }} [initialPrefs]
 */
export async function installDeterminismInitScript(context, initialPrefs = {}) {
  await context.addInitScript(
    ({ fixedEpoch, prefs }) => {
      // 1. Fixed Date (preserves explicit args like new Date(iso))
      const RealDate = globalThis.Date
      class FixedDate extends RealDate {
        constructor(...args) {
          if (args.length === 0) {
            super(fixedEpoch)
          } else {
            super(...args)
          }
        }
        static now() {
          return fixedEpoch
        }
      }
      FixedDate.parse = RealDate.parse
      FixedDate.UTC = RealDate.UTC
      globalThis.Date = FixedDate

      // 2. Seeded Math.random (Mulberry32)
      let state = 0x5f3759df
      globalThis.Math.random = () => {
        state = (state + 0x6d2b79f5) | 0
        let t = globalThis.Math.imul(state ^ (state >>> 15), 1 | state)
        t = (t + globalThis.Math.imul(t ^ (t >>> 7), 61 | t)) ^ t
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296
      }

      // 3. Deterministic baseline preferences in localStorage (only set defaults if absent so reloads preserve explicit bucket switches)
      try {
        const setIfMissing = (key, value) => {
          if (globalThis.localStorage.getItem(key) === null) {
            globalThis.localStorage.setItem(key, value)
          }
        }
        setIfMissing('orin.i18n.locale', 'pt-BR')
        setIfMissing('orin.theme.mode', prefs.themePreference ?? 'dark')
        setIfMissing('orin.theme.accent', prefs.accent ?? 'violet')
        setIfMissing('orin.theme.glassIntensity', prefs.glass ?? 'standard')
        setIfMissing('orin.theme.ambient', prefs.ambient ?? 'on')
        setIfMissing('orin.theme.reduceMotion', 'true')
        setIfMissing('orin.theme.chatWidth', 'compact')
        setIfMissing('orin.theme.chatFontSize', 'default')
        setIfMissing('orin.theme.chatToolContrast', 'standard')
        setIfMissing('orin.theme.userMessageStyle', 'bubble')
        setIfMissing('orin.theme.todoBarPlacement', 'agent-map')
      } catch {
        // ignore
      }
    },
    { fixedEpoch: FIXED_EPOCH_MS, prefs: initialPrefs },
  )
}

/**
 * Injects freeze CSS and optional test CSS (for sensitivity checks).
 * @param {import('@playwright/test').Page} page
 * @param {string | null} injectCss
 */
export async function injectControlStyles(page, injectCss = null) {
  await page.evaluate(
    ({ freezeCss, extraCss }) => {
      const doc = globalThis.document
      if (!doc.getElementById('orin-equiv-freeze')) {
        const style = doc.createElement('style')
        style.id = 'orin-equiv-freeze'
        style.textContent = freezeCss
        doc.head.appendChild(style)
      }
      if (extraCss && !doc.getElementById('orin-equiv-inject')) {
        const style = doc.createElement('style')
        style.id = 'orin-equiv-inject'
        style.textContent = extraCss
        doc.head.appendChild(style)
      }
    },
    { freezeCss: FREEZE_STYLE_CSS, extraCss: injectCss },
  )
}

/**
 * Waits for web fonts and DOM stability (same element count and scrollHeight across consecutive checks).
 * @param {import('@playwright/test').Page} page
 * @param {{ maxWaitMs?: number }} [options]
 */
export async function waitForStableDom(page, options = {}) {
  const maxWaitMs = options.maxWaitMs ?? 2500
  await page.evaluate(async () => {
    const doc = globalThis.document
    if (doc.fonts && doc.fonts.ready) {
      await doc.fonts.ready
    }
    if (typeof doc.getAnimations === 'function') {
      for (const anim of doc.getAnimations()) {
        try {
          anim.finish()
        } catch {
          anim.pause()
        }
      }
    }
  })

  const deadline = Date.now() + maxWaitMs
  let lastSig = ''
  let stableStreak = 0
  while (Date.now() < deadline) {
    const sig = await page.evaluate(() => {
      const doc = globalThis.document
      const count = doc.querySelectorAll('*').length
      const bodyH = doc.body ? doc.body.scrollHeight : 0
      const bodyW = doc.body ? doc.body.scrollWidth : 0
      return `${count}:${bodyW}:${bodyH}`
    })
    if (sig === lastSig) {
      stableStreak += 1
      if (stableStreak >= 2) break
    } else {
      lastSig = sig
      stableStreak = 0
    }
    await new Promise((resolveSleep) => {
      const t = setTimeout(resolveSleep, 80)
      if (typeof t.unref === 'function') t.unref()
    })
  }

  await page.evaluate(
    () =>
      new Promise((resolveFrame) => {
        globalThis.requestAnimationFrame(() => {
          globalThis.requestAnimationFrame(() => resolveFrame(undefined))
        })
      }),
  )
}

/**
 * Applies a matrix combination in-place on an already mounted page (updating localStorage,
 * HTML attributes matching ThemeContext.tsx, colorScheme media and viewport width).
 *
 * @param {import('@playwright/test').Page} page
 * @param {import('./matrix.mjs').MatrixCombination} combo
 * @param {{ width: number; height: number; colorScheme: 'dark' | 'light' }} currentState
 */
export async function applyCombinationInPlace(page, combo, currentState) {
  const targetScheme = combo.colorScheme ?? 'dark'
  if (currentState.colorScheme !== targetScheme) {
    await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: targetScheme })
    currentState.colorScheme = targetScheme
  }

  if (currentState.width !== combo.width || currentState.height !== combo.height) {
    await page.setViewportSize({ width: combo.width, height: combo.height })
    currentState.width = combo.width
    currentState.height = combo.height
  }

  await page.evaluate((c) => {
    const root = globalThis.document.documentElement
    try {
      globalThis.localStorage.setItem('orin.theme.mode', c.themePreference)
      globalThis.localStorage.setItem('orin.theme.accent', c.accent)
      globalThis.localStorage.setItem('orin.theme.glassIntensity', c.glass)
      globalThis.localStorage.setItem('orin.theme.ambient', c.ambient)
      globalThis.localStorage.setItem('orin.theme.reduceMotion', 'true')
    } catch {
      // ignore
    }
    root.setAttribute('data-theme', c.resolvedTheme)
    root.setAttribute('data-theme-preference', c.themePreference)
    root.setAttribute('data-accent', c.accent)
    root.setAttribute('data-ambient', c.ambient)
    root.setAttribute('data-glass', c.glass)
    root.setAttribute('data-reduce-motion', 'true')
    root.setAttribute('data-window-active', 'true')
    root.setAttribute('data-desktop', c.desktop ? 'true' : 'false')
    root.setAttribute('data-chat-contrast', c.contrast ?? 'standard')
    root.setAttribute('data-user-message-style', c.messageStyle ?? 'bubble')
    if (globalThis.document.body) {
      globalThis.document.body.classList.add('reduce-motion')
    }
    // Force full Blink style cascade invalidation (avoids stale inherited custom-property
    // color caches on descendants when switching data-theme in place).
    const invalidator = globalThis.document.createElement('style')
    invalidator.id = 'orin-equiv-invalidate'
    invalidator.textContent = 'html, body, * { --orin-equiv-tick: 1; }'
    globalThis.document.head.appendChild(invalidator)
    void root.offsetHeight
    invalidator.remove()
    void root.offsetHeight
  }, combo)

  await page.evaluate(
    () =>
      new Promise((resolveFrame) => {
        globalThis.requestAnimationFrame(() => {
          globalThis.requestAnimationFrame(() => resolveFrame(undefined))
        })
      }),
  )
}

/**
 * Captures computed styles of every element and its active pseudo-elements (`::before`, `::after`,
 * `::placeholder`, `::marker`) on the current page, deduplicating styles inside the browser
 * before transferring over CDP.
 *
 * @param {import('@playwright/test').Page} page
 * @param {StylePool} pool
 * @param {{ propertyPrefixes?: string[] | null }} [options] Reads only the properties with these prefixes
 */
export async function captureFullDomSnapshot(page, pool, options = {}) {
  const raw = await page.evaluate((prefixes) => {
    const doc = globalThis.document
    const win = globalThis.window
    const IGNORED = new Set(['SCRIPT', 'STYLE', 'LINK', 'META', 'TITLE', 'HEAD', 'NOSCRIPT', 'TEMPLATE'])
    const TOOL_IDS = new Set(['orin-equiv-freeze', 'orin-equiv-inject'])

    /** @type {Map<string, number>} */
    const localPoolIndex = new Map()
    /** @type {Array<Record<string, string>>} */
    const localStyles = []

    function internStyle(cs) {
      /** @type {Record<string, string>} */
      const map = {}
      const parts = []
      const len = cs.length
      for (let i = 0; i < len; i += 1) {
        const prop = cs[i]
        if (!prop || prop.startsWith('--')) continue
        if (prefixes && !prefixes.some((prefix) => prop.startsWith(prefix))) continue
        const val = cs.getPropertyValue(prop)
        map[prop] = val
        parts.push(`${prop}:${val}`)
      }
      const key = parts.join('\u0001')
      let idx = localPoolIndex.get(key)
      if (idx === undefined) {
        idx = localStyles.length
        localStyles.push(map)
        localPoolIndex.set(key, idx)
      }
      return idx
    }

    function segmentFor(el, siblingIdx) {
      const tag = el.tagName.toLowerCase()
      const cls = el.classList && el.classList.length > 0
        ? `.${Array.from(new Set(Array.from(el.classList))).sort().join('.')}`
        : ''
      return `${tag}${cls}[${siblingIdx}]`
    }

    /** @type {Array<{ id: string; s: number; p?: Record<string, number> }>} */
    const elements = []

    function visit(el, parentPath, siblingIdx) {
      const tag = el.tagName.toUpperCase()
      if (IGNORED.has(tag)) return
      if (el.id && TOOL_IDS.has(el.id)) return

      const seg = segmentFor(el, siblingIdx)
      const fullPath = parentPath ? `${parentPath} > ${seg}` : seg

      const cs = win.getComputedStyle(el)
      const styleIdx = internStyle(cs)
      /** @type {Record<string, number>} */
      const pseudos = {}

      for (const pseudo of ['::before', '::after']) {
        const pcs = win.getComputedStyle(el, pseudo)
        const content = pcs.getPropertyValue('content')
        if (content && content !== 'none' && content !== 'normal') {
          pseudos[pseudo] = internStyle(pcs)
        }
      }

      if ((tag === 'INPUT' || tag === 'TEXTAREA') && el.getAttribute('placeholder')) {
        const pcs = win.getComputedStyle(el, '::placeholder')
        pseudos['::placeholder'] = internStyle(pcs)
      }

      if (cs.getPropertyValue('display') === 'list-item') {
        const pcs = win.getComputedStyle(el, '::marker')
        pseudos['::marker'] = internStyle(pcs)
      }

      const entry = { id: fullPath, s: styleIdx }
      if (Object.keys(pseudos).length > 0) {
        entry.p = pseudos
      }
      elements.push(entry)

      // Ignore canvas internal fallback contents
      if (tag === 'CANVAS') return

      let childIdx = 0
      for (const child of el.children) {
        const childTag = child.tagName.toUpperCase()
        if (IGNORED.has(childTag)) continue
        if (child.id && TOOL_IDS.has(child.id)) continue
        // The empty banner stack is `display: none`; it did not exist in the base commit.
        if (child.matches('.app-banner-stack:empty')) continue
        visit(child, fullPath, childIdx)
        childIdx += 1
      }
    }

    if (doc.documentElement) {
      visit(doc.documentElement, '', 0)
    }

    return { styles: localStyles, elements }
  }, options.propertyPrefixes ?? null)

  const hashByLocalIdx = raw.styles.map((styleMap) => pool.intern(styleMap))
  const elements = raw.elements.map((item) => {
    const mapped = {
      id: item.id,
      style: hashByLocalIdx[item.s],
    }
    if (item.p) {
      /** @type {Record<string, string>} */
      const pseudos = {}
      for (const [pseudo, localIdx] of Object.entries(item.p)) {
        pseudos[pseudo] = hashByLocalIdx[localIdx]
      }
      mapped.pseudos = pseudos
    }
    return mapped
  })

  return { elements }
}

/**
 * Captures the declared transitions and animations. The regular capture freezes them, so a changed duration or a
 * lost `transition` would go unnoticed there. Only these properties are read: the rest is moving.
 *
 * @param {import('@playwright/test').Page} page
 * @param {StylePool} pool
 */
export async function captureMotionSnapshot(page, pool) {
  const colorScheme = await page.evaluate(() => (globalThis.matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'))
  await page.emulateMedia({ reducedMotion: 'no-preference', colorScheme })
  await page.evaluate(() => {
    const doc = globalThis.document
    const freeze = doc.getElementById('orin-equiv-freeze')
    if (freeze) freeze.disabled = true
    doc.documentElement.setAttribute('data-reduce-motion', 'false')
    doc.body?.classList.remove('reduce-motion')
  })
  try {
    return await captureFullDomSnapshot(page, pool, { propertyPrefixes: ['transition', 'animation'] })
  } finally {
    await page.evaluate(() => {
      const doc = globalThis.document
      const freeze = doc.getElementById('orin-equiv-freeze')
      if (freeze) freeze.disabled = false
      doc.documentElement.setAttribute('data-reduce-motion', 'true')
      doc.body?.classList.add('reduce-motion')
    })
    await page.emulateMedia({ reducedMotion: 'reduce', colorScheme })
  }
}

/** Trees larger than this are containers, not controls: only the forced element itself is read. */
const MAX_STATE_TREE = 80

/** @type {Record<string, { classes: string[]; tree: boolean }>} */
const INTERACTIVE_STATES = {
  hover: { classes: ['hover'], tree: false },
  'focus-visible': { classes: ['focus-visible', 'focus'], tree: false },
  'hover-tree': { classes: ['hover'], tree: true },
  'active-tree': { classes: ['hover', 'active'], tree: true },
  'focus-within-tree': { classes: ['focus-within'], tree: true },
}

/**
 * Captures `hover` or `focus-visible` computed styles for all visible interactive elements
 * using CDP `CSS.forcePseudoState` one element at a time (no DOM mutation, no pointer side effects).
 *
 * @param {import('@playwright/test').Page} page
 * @param {import('@playwright/test').CDPSession} cdp
 * The `-tree` states also read the descendants of the forced element. `focus-within` targets every element that a
 * `:focus-within` rule of the page can match, because forcing it on the field would not reach the container.
 *
 * @param {'hover' | 'focus-visible' | 'hover-tree' | 'active-tree' | 'focus-within-tree'} state
 * @param {StylePool} pool
 */
export async function captureInteractiveStateSnapshot(page, cdp, state, pool) {
  const { classes: forcedClasses, tree } = INTERACTIVE_STATES[state]

  const evalResult = await cdp.send('Runtime.evaluate', {
    expression: `(() => {
      const doc = document;
      const win = window;
      const IGNORED = new Set(['SCRIPT', 'STYLE', 'LINK', 'META', 'TITLE', 'HEAD', 'NOSCRIPT', 'TEMPLATE']);
      const TOOL_IDS = new Set(['orin-equiv-freeze', 'orin-equiv-inject']);
      const selector = ${JSON.stringify(INTERACTIVE_SELECTOR)};

      function segmentFor(el, siblingIdx) {
        const tag = el.tagName.toLowerCase();
        const cls = el.classList && el.classList.length > 0
          ? '.' + Array.from(new Set(Array.from(el.classList))).sort().join('.')
          : '';
        return tag + cls + '[' + siblingIdx + ']';
      }

      const pathMap = new WeakMap();
      function indexTree(el, parentPath, siblingIdx) {
        const tag = el.tagName.toUpperCase();
        if (IGNORED.has(tag)) return;
        if (el.id && TOOL_IDS.has(el.id)) return;
        const seg = segmentFor(el, siblingIdx);
        const fullPath = parentPath ? parentPath + ' > ' + seg : seg;
        pathMap.set(el, fullPath);
        if (tag === 'CANVAS') return;
        let idx = 0;
        for (const child of el.children) {
          const cTag = child.tagName.toUpperCase();
          if (IGNORED.has(cTag)) continue;
          if (child.id && TOOL_IDS.has(child.id)) continue;
          if (child.matches('.app-banner-stack:empty')) continue;
          indexTree(child, fullPath, idx);
          idx += 1;
        }
      }
      if (doc.documentElement) indexTree(doc.documentElement, '', 0);

      function focusWithinTargets() {
        const found = new Set();
        const visitRules = (rules) => {
          for (const rule of rules) {
            if (rule.selectorText && rule.selectorText.includes(':focus-within')) {
              for (const part of rule.selectorText.split(',')) {
                const at = part.indexOf(':focus-within');
                if (at === -1) continue;
                const container = part.slice(0, at).trim() || '*';
                try {
                  for (const el of doc.querySelectorAll(container)) found.add(el);
                } catch {
                  // A comma inside :is()/:not() leaves an invalid fragment; the other fragments still match.
                }
              }
            }
            if (rule.cssRules) visitRules(rule.cssRules);
          }
        };
        for (const sheet of doc.styleSheets) {
          try {
            visitRules(sheet.cssRules);
          } catch {
            // Cross-origin sheet.
          }
        }
        return Array.from(doc.querySelectorAll('*')).filter((el) => found.has(el));
      }

      const candidates = ${state === 'focus-within-tree' ? 'focusWithinTargets()' : 'Array.from(doc.querySelectorAll(selector))'};
      const nodes = candidates.filter((el) => {
        if (!pathMap.has(el)) return false;
        const rect = el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return false;
        const cs = win.getComputedStyle(el);
        return cs.display !== 'none' && cs.visibility !== 'hidden' && cs.opacity !== '0';
      });
      globalThis.__orinEquivTargets = nodes;
      globalThis.__orinEquivPathMap = pathMap;
      return nodes.map((el) => pathMap.get(el));
    })()`,
    returnByValue: true,
  })

  /** @type {string[]} */
  const paths = evalResult?.result?.value ?? []
  const elements = []

  const extractFn = `function() {
    const win = window;
    const root = this;
    const styles = [];
    const indexByKey = new Map();
    function readStyle(cs) {
      const map = {};
      for (let i = 0; i < cs.length; i += 1) {
        const prop = cs[i];
        if (!prop || prop.startsWith('--')) continue;
        map[prop] = cs.getPropertyValue(prop);
      }
      const key = JSON.stringify(map);
      let index = indexByKey.get(key);
      if (index === undefined) {
        index = styles.length;
        styles.push(map);
        indexByKey.set(key, index);
      }
      return index;
    }
    function readElement(el) {
    const cs = win.getComputedStyle(el);
    const out = { path: globalThis.__orinEquivPathMap.get(el), style: readStyle(cs), pseudos: {} };
    for (const pseudo of ['::before', '::after']) {
      const pcs = win.getComputedStyle(el, pseudo);
      const content = pcs.getPropertyValue('content');
      if (content && content !== 'none' && content !== 'normal') {
        out.pseudos[pseudo] = readStyle(pcs);
      }
    }
    const tag = el.tagName.toUpperCase();
    if ((tag === 'INPUT' || tag === 'TEXTAREA') && el.getAttribute('placeholder')) {
      out.pseudos['::placeholder'] = readStyle(win.getComputedStyle(el, '::placeholder'));
    }
    if (cs.getPropertyValue('display') === 'list-item') {
      out.pseudos['::marker'] = readStyle(win.getComputedStyle(el, '::marker'));
    }
    return out;
    }
    const nodes = [root];
    if (${tree}) {
      const inside = Array.from(root.querySelectorAll('*')).filter((el) => globalThis.__orinEquivPathMap.has(el));
      if (inside.length <= ${MAX_STATE_TREE}) nodes.push(...inside);
    }
    return { styles, items: nodes.map(readElement) };
  }`

  try {
    for (let i = 0; i < paths.length; i += 1) {
      const objRes = await cdp.send('Runtime.evaluate', {
        expression: `globalThis.__orinEquivTargets[${i}]`,
        returnByValue: false,
      })
      const objectId = objRes?.result?.objectId
      if (!objectId) continue

      let nodeId = 0
      try {
        const nodeRes = await cdp.send('DOM.requestNode', { objectId })
        nodeId = nodeRes?.nodeId ?? 0
        if (!nodeId) continue

        await cdp.send('CSS.forcePseudoState', {
          nodeId,
          forcedPseudoClasses: forcedClasses,
        })

        const callRes = await cdp.send('Runtime.callFunctionOn', {
          objectId,
          functionDeclaration: extractFn,
          returnByValue: true,
        })

        const extracted = callRes?.result?.value
        const hashes = (extracted?.styles ?? []).map((map) => pool.intern(map))
        for (const [index, item] of (extracted?.items ?? []).entries()) {
          const entry = {
            id: index === 0 ? paths[i] : `${paths[i]} >>> ${item.path}`,
            style: hashes[item.style],
          }
          if (Object.keys(item.pseudos).length > 0) {
            /** @type {Record<string, string>} */
            const pseudos = {}
            for (const [pseudo, styleIndex] of Object.entries(item.pseudos)) {
              pseudos[pseudo] = hashes[styleIndex]
            }
            entry.pseudos = pseudos
          }
          elements.push(entry)
        }
      } finally {
        if (nodeId) {
          try {
            await cdp.send('CSS.forcePseudoState', { nodeId, forcedPseudoClasses: [] })
          } catch {
            // ignore
          }
        }
        try {
          await cdp.send('Runtime.releaseObject', { objectId })
        } catch {
          // ignore
        }
      }
    }
  } finally {
    await page.evaluate(() => {
      delete globalThis.__orinEquivTargets
      delete globalThis.__orinEquivPathMap
    })
  }

  return { elements }
}

/**
 * Applies a combination using fast in-place attribute switching within the same React bucket
 * (`(isLight, ambient)`), and only re-opens the screen when switching across React buckets so
 * React-driven DOM differences (such as the theme toggle glyph or ambient glow) match a full reload.
 *
 * @param {{
 *   page: import('@playwright/test').Page
 *   combo: import('./matrix.mjs').MatrixCombination
 *   currentState: { width: number; height: number; colorScheme: 'dark' | 'light'; reactBucket: string }
 *   screen: { open: (page: import('@playwright/test').Page, baseUrl: string) => Promise<void> }
 *   baseUrl: string
 *   injectCss?: string | null
 *   cdp?: import('@playwright/test').CDPSession | null
 * }} params
 */
export async function applyCombinationSmart({ page, combo, currentState, screen, baseUrl, injectCss = null, cdp = null }) {
  const nextBucket = getReactBucket(combo)
  if (currentState.reactBucket !== nextBucket) {
    const targetScheme = combo.colorScheme ?? 'dark'
    if (currentState.colorScheme !== targetScheme) {
      await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: targetScheme })
      currentState.colorScheme = targetScheme
    }
    if (currentState.width !== combo.width || currentState.height !== combo.height) {
      await page.setViewportSize({ width: combo.width, height: combo.height })
      currentState.width = combo.width
      currentState.height = combo.height
    }
    await page.evaluate((c) => {
      try {
        globalThis.localStorage.setItem('orin.theme.mode', c.themePreference)
        globalThis.localStorage.setItem('orin.theme.accent', c.accent)
        globalThis.localStorage.setItem('orin.theme.glassIntensity', c.glass)
        globalThis.localStorage.setItem('orin.theme.ambient', c.ambient)
        globalThis.localStorage.setItem('orin.theme.reduceMotion', 'true')
      } catch {
        // ignore
      }
    }, combo)
    await screen.open(page, baseUrl)
    await injectControlStyles(page, injectCss)
    await waitForStableDom(page)
    if (cdp) {
      await cdp.send('DOM.getDocument', { depth: 0 })
    }
    currentState.reactBucket = nextBucket
  }
  await applyCombinationInPlace(page, combo, currentState)
}

/**
 * Runs a full or filtered capture against a frontend root and saves deduplicated output to `--out`.
 *
 * @param {{
 *   root: string
 *   out: string
 *   screens?: string | string[]
 *   quick?: boolean
 *   set?: 'default' | 'extra'
 *   resume?: boolean
 *   port?: number
 *   injectCss?: string | null
 *   onProgress?: (msg: string) => void
 * }} options
 */
export async function runCapture(options) {
  const startedAt = Date.now()
  const screens = resolveScreens(options.screens)
  const combinations = orderByReactBucket(getMatrixCombinations({ quick: Boolean(options.quick), set: options.set }))
  const expectedComboIds = combinations.map((c) => c.id)
  const outPath = resolve(options.out)
  const isSingleFile = outPath.toLowerCase().endsWith('.json')
  const resume = Boolean(options.resume) && !isSingleFile

  let resolvedInjectCss = null
  if (options.injectCss) {
    resolvedInjectCss = existsSync(options.injectCss)
      ? readFileSync(options.injectCss, 'utf8')
      : String(options.injectCss)
  }

  if (!isSingleFile) {
    mkdirSync(join(outPath, 'screens'), { recursive: true })
  } else {
    mkdirSync(dirname(outPath), { recursive: true })
  }

  /** @type {Map<string, { combinations: number; elementsCaptured: number; pseudosCaptured: number; uniqueStyles: number }>} */
  const reusedScreens = new Map()
  if (resume) {
    for (const screen of screens) {
      const screenFile = join(outPath, 'screens', `${screen.id}.json`)
      const check = loadValidScreenCapture(screenFile, screen.id, expectedComboIds)
      if (check.valid) {
        reusedScreens.set(screen.id, check.stats)
      }
    }
  }

  const pendingScreens = screens.filter((s) => !reusedScreens.has(s.id))
  const screensOutput = {}
  let totalElementsCaptured = 0
  let totalPseudosCaptured = 0
  let totalUniqueStyles = 0

  if (pendingScreens.length === 0) {
    for (let sIdx = 0; sIdx < screens.length; sIdx += 1) {
      const screen = screens[sIdx]
      const stats = reusedScreens.get(screen.id)
      if (stats) {
        totalElementsCaptured += stats.elementsCaptured
        totalPseudosCaptured += stats.pseudosCaptured
        totalUniqueStyles += stats.uniqueStyles
        options.onProgress?.(
          `[${sIdx + 1}/${screens.length}] Tela "${screen.id}" ja integra em disco — pulando (${stats.combinations} combinacoes, ${stats.elementsCaptured} elementos, ${stats.pseudosCaptured} pseudos, ${stats.uniqueStyles} estilos unicos).`,
        )
      }
    }
    const durationMs = Date.now() - startedAt
    const meta = {
      root: resolve(options.root),
      quick: Boolean(options.quick),
      resumedScreens: reusedScreens.size,
      screenCount: screens.length,
      combinationCount: combinations.length,
      totalElementsCaptured,
      totalPseudosCaptured,
      totalUniqueStyles,
      durationMs,
    }
    writeJsonAtomic(
      join(outPath, 'manifest.json'),
      {
        version: 1,
        meta,
        screenIds: screens.map((s) => s.id),
      },
      2,
    )
    return { outPath, meta }
  }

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
    const cdp = await context.newCDPSession(page)
    await cdp.send('DOM.enable')
    await cdp.send('CSS.enable')

    const currentState = {
      width: 1440,
      height: 900,
      colorScheme: /** @type {'dark' | 'light'} */ ('dark'),
      reactBucket: 'dark:on',
    }
    let capturedInThisRun = 0

    for (let sIdx = 0; sIdx < screens.length; sIdx += 1) {
      const screen = screens[sIdx]
      const reused = reusedScreens.get(screen.id)
      if (reused) {
        totalElementsCaptured += reused.elementsCaptured
        totalPseudosCaptured += reused.pseudosCaptured
        totalUniqueStyles += reused.uniqueStyles
        options.onProgress?.(
          `[${sIdx + 1}/${screens.length}] Tela "${screen.id}" ja integra em disco — pulando (${reused.combinations} combinacoes, ${reused.elementsCaptured} elementos, ${reused.pseudosCaptured} pseudos, ${reused.uniqueStyles} estilos unicos).`,
        )
        continue
      }

      const screenStart = Date.now()
      options.onProgress?.(`[${sIdx + 1}/${screens.length}] Capturando tela "${screen.id}" (${screen.label})...`)

      // Reset viewport, media and initial bucket before opening each screen
      if (currentState.width !== 1440 || currentState.height !== 900) {
        await page.setViewportSize({ width: 1440, height: 900 })
        currentState.width = 1440
        currentState.height = 900
      }
      if (currentState.colorScheme !== 'dark') {
        await page.emulateMedia({ reducedMotion: 'reduce', colorScheme: 'dark' })
        currentState.colorScheme = 'dark'
      }
      if (capturedInThisRun > 0) {
        await page.evaluate(() => {
          try {
            globalThis.localStorage.setItem('orin.theme.mode', 'dark')
            globalThis.localStorage.setItem('orin.theme.accent', 'violet')
            globalThis.localStorage.setItem('orin.theme.glassIntensity', 'standard')
            globalThis.localStorage.setItem('orin.theme.ambient', 'on')
            globalThis.localStorage.setItem('orin.theme.reduceMotion', 'true')
          } catch {
            // ignore
          }
        })
      }
      currentState.reactBucket = 'dark:on'

      await screen.open(page, server.url)
      await injectControlStyles(page, resolvedInjectCss)
      await waitForStableDom(page)

      // Ensure DOM agent has a fresh document root for this page navigation
      await cdp.send('DOM.getDocument', { depth: 0 })

      const pool = new StylePool()
      const comboData = {}
      let screenElements = 0
      let screenPseudos = 0

      for (const combo of combinations) {
        await applyCombinationSmart({
          page,
          combo,
          currentState,
          screen,
          baseUrl: server.url,
          injectCss: resolvedInjectCss,
          cdp,
        })
        const snap = combo.interactiveState
          ? await captureInteractiveStateSnapshot(page, cdp, combo.interactiveState, pool)
          : combo.motion
            ? await captureMotionSnapshot(page, pool)
            : await captureFullDomSnapshot(page, pool)
        comboData[combo.id] = snap
        screenElements += snap.elements.length
        for (const el of snap.elements) {
          if (el.pseudos) screenPseudos += Object.keys(el.pseudos).length
        }
      }

      const screenPayload = {
        id: screen.id,
        label: screen.label,
        path: screen.path,
        styles: pool.toJSON(),
        combinations: comboData,
        stats: {
          combinations: combinations.length,
          elementsCaptured: screenElements,
          pseudosCaptured: screenPseudos,
          uniqueStyles: pool.size,
          durationMs: Date.now() - screenStart,
        },
      }

      totalElementsCaptured += screenElements
      totalPseudosCaptured += screenPseudos
      totalUniqueStyles += pool.size
      capturedInThisRun += 1

      if (isSingleFile) {
        screensOutput[screen.id] = screenPayload
      } else {
        writeJsonAtomic(join(outPath, 'screens', `${screen.id}.json`), screenPayload)
      }

      options.onProgress?.(
        `    -> ${screen.id}: ${combinations.length} combinacoes, ${screenElements} elementos, ${screenPseudos} pseudos, ${pool.size} estilos unicos (${Date.now() - screenStart}ms)`,
      )
    }

    const durationMs = Date.now() - startedAt
    const meta = {
      root: resolve(options.root),
      quick: Boolean(options.quick),
      resumedScreens: reusedScreens.size,
      screenCount: screens.length,
      combinationCount: combinations.length,
      totalElementsCaptured,
      totalPseudosCaptured,
      totalUniqueStyles,
      durationMs,
    }

    if (isSingleFile) {
      writeJsonAtomic(outPath, {
        version: 1,
        meta,
        screens: screensOutput,
      })
    } else {
      writeJsonAtomic(
        join(outPath, 'manifest.json'),
        {
          version: 1,
          meta,
          screenIds: screens.map((s) => s.id),
        },
        2,
      )
    }

    await context.close()
    return { outPath, meta }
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

/**
 * Helper to avoid unused warning if timers need explicit cleanup.
 */
export function clearSafeTimeout(timer) {
  clearTimeout(timer)
}
