import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import postcss from 'postcss'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'
import {
  PROTECTED_SURFACE_ENTRIES,
  PROTECTED_SURFACE_EXCEPTIONS,
  getAllProtectedResetCssVars,
} from '../../src/features/themes/protectedSurfaces'
import {
  analyzeSourceForProtection,
  evaluateProtectionGuard,
  walkFrontendProductionCode,
} from './support/protectedSurfacesAnalyzer'
import { walkProductionFiles } from './support/themePartsAnalyzer'

/** These tests parse the whole frontend source; a busy machine takes far longer than the default timeout. */
const SCAN_TIMEOUT_MS = 120_000
const THIS_DIR = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND_ROOT = path.resolve(THIS_DIR, '../..')
const SRC_ROOT = path.join(FRONTEND_ROOT, 'src')
const PROTECTED_CSS_PATH = path.join(SRC_ROOT, 'styles/protectedSurface.css')
const MAIN_TSX_PATH = path.join(SRC_ROOT, 'main.tsx')

function loadProductionCodeInputs(): Array<{ file: string; content: string }> {
  const files = walkFrontendProductionCode(SRC_ROOT, FRONTEND_ROOT)
  return files.map((file) => ({
    file,
    content: fs.readFileSync(path.join(FRONTEND_ROOT, file), 'utf-8'),
  }))
}

describe('protected surfaces AST & CSS guard (Pacote 1D)', () => {
  it('verifies every file with type="password" or approval API calls is cataloged or explicitly justified, and every cataloged surface wires ProtectedSurface', () => {
    const sources = loadProductionCodeInputs()
    const report = evaluateProtectionGuard(
      sources,
      PROTECTED_SURFACE_ENTRIES,
      PROTECTED_SURFACE_EXCEPTIONS,
    )

    expect(
      report.missingCatalogFiles,
      `Catalog/exception files missing on disk:\n${report.missingCatalogFiles.join('\n')}`,
    ).toEqual([])

    expect(
      report.unregisteredSensitiveFiles.map(
        (item) =>
          `${item.file}: ${item.findings.map((f) => `${f.kind}@L${f.line} (${f.detail})`).join(', ')}`,
      ),
      'Unregistered sensitive files found (add to PROTECTED_SURFACE_ENTRIES with ProtectedSurface, or justify in PROTECTED_SURFACE_EXCEPTIONS):',
    ).toEqual([])

    expect(
      report.unprotectedCatalogFiles,
      `Cataloged surfaces that do not wire useProtectedSurface / <ProtectedSurface>:\n${report.unprotectedCatalogFiles.join('\n')}`,
    ).toEqual([])

    expect(
      report.staleExceptions,
      `Stale exceptions with no type="password" or approval API call:\n${report.staleExceptions.join('\n')}`,
    ).toEqual([])

    expect(
      report.unusedProtections,
      `useProtectedSurface() results that never reach a JSX element:\n${report.unusedProtections.join('\n')}`,
    ).toEqual([])

    expect(
      report.elementCountMismatches,
      `Protected elements differ from the catalog (update "elements" only after checking each one):\n${report.elementCountMismatches.join('\n')}`,
    ).toEqual([])
  }, SCAN_TIMEOUT_MS)

  it('fails when one of the protected elements of a file loses the spread, or the hook result is never used', () => {
    const entry = {
      id: 'two-forms',
      component: 'TwoForms',
      file: 'src/features/demo/TwoForms.tsx',
      category: 'secrets',
      protectedElement: '<form> x2',
      elements: 2,
      hasOrinSeal: false,
      implemented: true,
    } as const
    const source = (second: string) => `
      import { useProtectedSurface } from '../../components/ProtectedSurface'
      export function TwoForms() {
        const guard = useProtectedSurface()
        return <><form {...guard}><input type="password" /></form><form ${second}><input type="password" /></form></>
      }
    `
    const evaluate = (content: string) => evaluateProtectionGuard([{ file: entry.file, content }], [entry], [])
    expect(evaluate(source('{...guard}')).elementCountMismatches).toEqual([])
    expect(evaluate(source('')).elementCountMismatches).toHaveLength(1)

    const unused = `
      import { useProtectedSurface } from '../../components/ProtectedSurface'
      export function Unused() { const guard = useProtectedSurface(); return <form data-x={String(guard)} /> }
    `
    expect(analyzeSourceForProtection('src/features/demo/Unused.tsx', unused).unusedProtections).toHaveLength(1)
  })

  it('treats options that lift a safeguard as sensitive', () => {
    const analysis = analyzeSourceForProtection(
      'src/features/demo/Trust.tsx',
      `export const once = { confirm_untrusted: true }; export const off = { trust_workspace: false }`,
    )
    expect(analysis.findings.map((f) => `${f.kind}:${f.detail}`)).toEqual(['approval-option:confirm_untrusted'])
  })

  it('treats calls that return a one-time secret as sensitive', () => {
    const analysis = analyzeSourceForProtection(
      'src/features/demo/Reveal.tsx',
      `export async function run(client: unknown) { return (await resetUserPassword(client, 'u1')).password }`,
    )
    expect(analysis.findings.map((f) => f.detail)).toEqual(['resetUserPassword(...)'])
  })

  /**
   * A token computed on an ancestor (`.pipelines-page { --pl-text: var(--orin-text-primary) }`) reaches a protected
   * surface already carrying the theme color: `data-theme` on the surface does not compute it again.
   */
  it('recomputes inside protected surfaces every token that a component derives from theme tokens', () => {
    const LEAF_TOKENS = new Map([
      ['--quota-color', '.quota-ring defines and reads it on the same element, and never contains a protected surface'],
      ['--orin-chat-panel-bottom', 'a distance, not a color: only the side panels of the conversation read it, to end above the floating composer'],
    ])
    const PROTECTED_SCOPE = '[data-orin-protected][data-theme]'
    const missing: string[] = []
    // `--_x` is private to one stylesheet and read only by the bubble that declares it (and its pseudo-elements). A
    // protected surface inherits the value, but nothing in it reads the name.
    const PRIVATE_SUBJECTS: Record<string, RegExp> = {
      'src/styles/bubbleShapes.css': /\.bubble--(?:user|assistant)(?::where\([^)]*\))?(?:::(?:before|after))?$/,
    }
    const privateReaders: string[] = []
    for (const ext of ['.css', '.tsx', '.ts'] as const) {
      for (const rel of walkProductionFiles(SRC_ROOT, FRONTEND_ROOT, ext)) {
        const content = fs.readFileSync(path.join(FRONTEND_ROOT, rel), 'utf-8')
        if (!content.includes('--_')) continue
        const subject = PRIVATE_SUBJECTS[rel]
        if (!subject) {
          privateReaders.push(rel)
          continue
        }
        postcss.parse(content).walkDecls((decl) => {
          if (!decl.value.includes('var(--_') || decl.parent?.type !== 'rule') return
          for (const selector of (decl.parent as postcss.Rule).selectors) {
            if (!subject.test(selector.trim())) privateReaders.push(`${rel}: ${selector}`)
          }
        })
      }
    }
    expect(privateReaders, 'Private --_ tokens read outside the element that declares them').toEqual([])
    const usedExceptions = new Set<string>()
    for (const rel of walkProductionFiles(SRC_ROOT, FRONTEND_ROOT, '.css')) {
      if (rel === 'src/styles/protectedSurface.css') continue
      const derived = new Map<string, string>()
      const recomputed = new Map<string, string>()
      const byVariant = { dark: new Set<string>(), light: new Set<string>() }
      postcss.parse(fs.readFileSync(path.join(FRONTEND_ROOT, rel), 'utf-8')).walkDecls(/^--/, (decl) => {
        const rule = decl.parent
        if (rule?.type !== 'rule') return
        const selectors = (rule as postcss.Rule).selectors
        if (selectors.includes('[data-theme="dark"]')) byVariant.dark.add(decl.prop)
        if (selectors.includes('[data-theme="light"]')) byVariant.light.add(decl.prop)
        if (/^--(?:orin-part-|tw-|_)/.test(decl.prop) || !decl.value.includes('var(')) return
        if (selectors.includes(PROTECTED_SCOPE)) recomputed.set(decl.prop, decl.value)
        // A block on the surface's own attributes computes there; one that only matches the root does not
        if (selectors.some((s) => /^\[data-(?:theme|accent|glass|orin-protected)[^\s>+~.#]*$/.test(s))) return
        derived.set(decl.prop, decl.value)
      })
      for (const [prop, value] of derived) {
        if (LEAF_TOKENS.has(prop)) usedExceptions.add(prop)
        // Both variants define it, so the surface's own `data-theme` computes it again
        else if (byVariant.dark.has(prop) && byVariant.light.has(prop)) continue
        else if (recomputed.get(prop) !== value) missing.push(`${rel}: ${prop}`)
      }
    }
    expect(missing, `Tokens to add to a "${PROTECTED_SCOPE}" selector:\n${missing.join('\n')}`).toEqual([])
    expect([...usedExceptions]).toEqual([...LEAF_TOKENS.keys()])
  }, SCAN_TIMEOUT_MS)

  it('fails on a synthetic negative case containing an unregistered type="password" input (literal or conditional)', () => {
    const syntheticLiteral = `
      export function UnregisteredSecretForm() {
        return <form><input type="password" name="token" /></form>
      }
    `
    const syntheticTernary = `
      export function UnregisteredToggleSecret({ show }: { show: boolean }) {
        return <form><input type={show ? 'text' : 'password'} /></form>
      }
    `
    const report = evaluateProtectionGuard(
      [
        { file: 'src/features/demo/UnregisteredSecretForm.tsx', content: syntheticLiteral },
        { file: 'src/features/demo/UnregisteredToggleSecret.tsx', content: syntheticTernary },
      ],
      [],
      [],
    )

    expect(report.unregisteredSensitiveFiles).toHaveLength(2)
    expect(report.unregisteredSensitiveFiles[0].findings[0]).toMatchObject({
      kind: 'password-input',
      detail: '<input type="password">',
    })
    expect(report.unregisteredSensitiveFiles[1].findings[0]).toMatchObject({
      kind: 'password-input',
    })
  })

  it('fails on a synthetic negative case calling an approval API without being cataloged', () => {
    const syntheticApproval = `
      import { approvePlugin } from '../../api/plugins'
      export function UnregisteredPluginApprover({ client, id }: { client: any; id: string }) {
        return <button onClick={() => void approvePlugin(client, id)}>Aprovar</button>
      }
    `
    const syntheticToolPerm = `
      import { submitToolPermission } from '../../api/conversations'
      export function UnregisteredToolApprover({ client }: { client: any }) {
        return <button onClick={() => void submitToolPermission(client, 'c1', 'r1', 'allow')}>Permitir</button>
      }
    `
    const report = evaluateProtectionGuard(
      [
        { file: 'src/features/demo/UnregisteredPluginApprover.tsx', content: syntheticApproval },
        { file: 'src/features/demo/UnregisteredToolApprover.tsx', content: syntheticToolPerm },
      ],
      [],
      [],
    )

    expect(report.unregisteredSensitiveFiles).toHaveLength(2)
    expect(report.unregisteredSensitiveFiles[0].findings[0]).toMatchObject({
      kind: 'approval-api-call',
      detail: 'approvePlugin(...)',
    })
    expect(report.unregisteredSensitiveFiles[1].findings[0]).toMatchObject({
      kind: 'approval-api-call',
      detail: 'submitToolPermission(...)',
    })
  })

  it('fails when a cataloged surface forgets to import/use ProtectedSurface', () => {
    const analysis = analyzeSourceForProtection(
      'src/features/demo/BrokenCard.tsx',
      `export function BrokenCard() { return <section><input type="password" /></section> }`,
    )
    expect(analysis.usesProtection).toBe(false)

    const report = evaluateProtectionGuard(
      [
        {
          file: 'src/features/demo/BrokenCard.tsx',
          content: `export function BrokenCard() { return <section><input type="password" /></section> }`,
        },
      ],
      [
        {
          id: 'broken-card',
          component: 'BrokenCard',
          file: 'src/features/demo/BrokenCard.tsx',
          category: 'secrets',
          protectedElement: '<section>',
          hasOrinSeal: false,
          implemented: true,
        },
      ],
      [],
    )
    expect(report.unprotectedCatalogFiles).toEqual(['src/features/demo/BrokenCard.tsx'])
  })

  it('resets every --orin-part-*, --orin-image-* and --orin-mascot-accent* variable (from parts.json and production CSS) to initial in protectedSurface.css', () => {
    const css = fs.readFileSync(PROTECTED_CSS_PATH, 'utf-8')
    const resetVars = new Set<string>()
    for (const match of css.matchAll(/(--orin-(?:part|image|mascot)-[a-z0-9-]+)\s*:\s*initial\s*;/g)) {
      resetVars.add(match[1])
    }

    // 1. Every variable generated from parts.json + section 6 images must be reset
    const missingFromContract = getAllProtectedResetCssVars().filter((v) => !resetVars.has(v))
    expect(
      missingFromContract,
      `Variables from parts.json / section 6 missing initial reset in protectedSurface.css:\n${missingFromContract.join('\n')}`,
    ).toEqual([])

    // 2. Every --orin-part-* variable referenced in any production CSS file must also be reset
    const cssFiles = walkProductionFiles(SRC_ROOT, FRONTEND_ROOT, '.css')
    const usedPartVars = new Set<string>()
    for (const rel of cssFiles) {
      if (rel === 'src/styles/protectedSurface.css') continue
      const content = fs.readFileSync(path.join(FRONTEND_ROOT, rel), 'utf-8')
      for (const match of content.matchAll(/--orin-part-[a-z0-9-]+/g)) {
        usedPartVars.add(match[0])
      }
    }
    const missingUsedPartVars = [...usedPartVars].filter((v) => !resetVars.has(v)).sort()
    expect(
      missingUsedPartVars,
      `--orin-part-* variables used in production CSS but not reset in protectedSurface.css:\n${missingUsedPartVars.join('\n')}`,
    ).toEqual([])
  })

  it('includes all 13 inherited text resets, isolation/background/position/z-index, composer menu lift, and main.tsx import', () => {
    const css = fs.readFileSync(PROTECTED_CSS_PATH, 'utf-8')
    const requiredDeclarations = [
      'isolation: isolate;',
      'color: var(--orin-text-primary);',
      '-webkit-text-fill-color: currentColor;',
      'font: 400 1rem/1.5 var(--orin-font-sans);',
      'letter-spacing: normal;',
      'word-spacing: normal;',
      'line-height: 1.5;',
      'text-indent: 0;',
      'text-transform: none;',
      'text-shadow: none;',
      'text-align: start;',
      'white-space: normal;',
      'visibility: visible;',
      'cursor: auto;',
      'background-color: var(--orin-surface-1);',
      'position: relative;',
      'z-index: 1;',
      '.chat__foot > .composer:is([data-menu-open="true"], :has([aria-haspopup][aria-expanded="true"]))',
    ]

    for (const snippet of requiredDeclarations) {
      expect(css, `protectedSurface.css missing "${snippet}"`).toContain(snippet)
    }

    // The opaque background must win over the component's class, so it cannot sit inside :where()
    expect(css).toMatch(/^\[data-orin-protected\]\[data-theme\]:not\(\[data-orin-protected~="transparent"\]\) \{\s*background-color/m)

    // A protected root that is itself a form control must beat the preflight's `button { letter-spacing: inherit }`
    const controlReset = css.match(/:is\(button, input, select, textarea\):where\([^{]*\{([^}]*)\}/)?.[1] ?? ''
    expect(controlReset).toContain('color: var(--orin-text-primary);')
    expect(controlReset).toContain('font: 400 1rem/1.5 var(--orin-font-sans);')
    expect(controlReset).toContain('letter-spacing: normal;')

    // Ensure main.tsx imports protectedSurface.css as the final stylesheet
    const mainTsx = fs.readFileSync(MAIN_TSX_PATH, 'utf-8')
    const styleImports = [...mainTsx.matchAll(/import\s+['"]\.\/styles\/([^'"]+)['"]/g)].map(
      (m) => m[1],
    )
    expect(styleImports[styleImports.length - 1]).toBe('protectedSurface.css')
  })

  it('restricts approveThemeCss and /css/approve strictly to ThemeCssApprovalDialog.tsx and api/themes.ts across frontend/src', () => {
    const ALLOWED_SYMBOL_FILES = new Set([
      'src/api/themes.ts',
      'src/features/themes/css/ThemeCssApprovalDialog.tsx',
    ])
    const ALLOWED_ENDPOINT_FILES = new Set(['src/api/themes.ts'])
    const CSS_APPROVE_PATH_RE = /\/css\/approve(?:$|[?#/])/i

    function scanForDisallowedCssApproval(
      sources: ReadonlyArray<{ file: string; content: string }>,
    ): string[] {
      const violations: string[] = []
      for (const { file, content } of sources) {
        const scriptKind = file.endsWith('.tsx')
          ? ts.ScriptKind.TSX
          : file.endsWith('.jsx')
            ? ts.ScriptKind.JSX
            : ts.ScriptKind.TS
        const sf = ts.createSourceFile(file, content, ts.ScriptTarget.Latest, true, scriptKind)

        const visit = (node: ts.Node) => {
          if (ts.isIdentifier(node) && node.text === 'approveThemeCss') {
            if (!ALLOWED_SYMBOL_FILES.has(file)) {
              const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1
              violations.push(`${file}:${line} uses approveThemeCss outside ThemeCssApprovalDialog.tsx`)
            }
          } else if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
            if (CSS_APPROVE_PATH_RE.test(node.text) && !ALLOWED_ENDPOINT_FILES.has(file)) {
              const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1
              violations.push(`${file}:${line} references "${node.text}" outside api/themes.ts`)
            }
          } else if (ts.isTemplateExpression(node)) {
            const combined = [node.head.text, ...node.templateSpans.map((s) => s.literal.text)].join('${...}')
            if (CSS_APPROVE_PATH_RE.test(combined) && !ALLOWED_ENDPOINT_FILES.has(file)) {
              const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1
              violations.push(`${file}:${line} references "${combined}" outside api/themes.ts`)
            }
          }
          ts.forEachChild(node, visit)
        }
        visit(sf)
      }
      return violations
    }

    // 1. Scan all real production code in frontend/src
    const sources = loadProductionCodeInputs()
    const violations = scanForDisallowedCssApproval(sources)
    expect(
      violations,
      `approveThemeCss / /css/approve must ONLY be called from ThemeCssApprovalDialog.tsx (and defined in api/themes.ts):\n${violations.join('\n')}`,
    ).toEqual([])

    // 2. Confirm the guard catches unauthorized symbol usage and direct endpoint calls
    expect(
      scanForDisallowedCssApproval([
        {
          file: 'src/features/themes/editor/ThemeEditorPanel.tsx',
          content: `import { approveThemeCss } from '../../../api/themes'\nexport const run = (c: any) => approveThemeCss(c, 'id', 'hash')`,
        },
      ]),
    ).toHaveLength(2)

    expect(
      scanForDisallowedCssApproval([
        {
          file: 'src/features/themes/editor/ThemeEditorPanel.tsx',
          content: `export const run = (c: any, id: string) => c.request({ path: \`/v1/themes/\${id}/css/approve\`, method: 'POST' })`,
        },
      ]),
    ).toHaveLength(1)
  }, SCAN_TIMEOUT_MS)
})
