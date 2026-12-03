import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'

export type DesignGuardRule =
  | 'raw-tailwind-palette'
  | 'css-prefers-color-scheme'
  | 'arbitrary-text-px'
  | 'reload-page-copy'

export type DesignGuardViolation = {
  file: string
  rule: DesignGuardRule
  line: number
  match: string
}

export type DesignGuardAllowlist = Record<string, Partial<Record<DesignGuardRule, number>>>

const RAW_TAILWIND_PALETTE_RE =
  /\b(?:bg|text|border|ring|from|to|via)-(?:slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d{2,3}(?:\/\d+)?\b/g

const CSS_PREFERS_COLOR_SCHEME_RE = /@media\s*\([^)]*prefers-color-scheme/g

const ARBITRARY_TEXT_PX_RE = /\btext-\[[\d.]+(?:px|rem|em)\](?:\/[^\s"'`]+)?/g

const RELOAD_PAGE_COPY_RE =
  /\b(reload(ing)?\s+(the|this)\s+page|recarregue\s+a\s+p[áa]gina|atualize\s+a\s+p[áa]gina)\b/i

function lineNumberAt(source: string, index: number): number {
  let line = 1
  for (let i = 0; i < index; i += 1) {
    if (source.charCodeAt(i) === 10) line += 1
  }
  return line
}

function collectRegexViolations(
  relFile: string,
  source: string,
  rule: DesignGuardRule,
  pattern: RegExp,
): DesignGuardViolation[] {
  const results: DesignGuardViolation[] = []
  const re = new RegExp(pattern.source, pattern.flags.includes('g') ? pattern.flags : `${pattern.flags}g`)
  let m: RegExpExecArray | null
  while ((m = re.exec(source)) !== null) {
    results.push({
      file: relFile,
      rule,
      line: lineNumberAt(source, m.index),
      match: m[0],
    })
  }
  return results
}

export function scanFileContent(relFile: string, source: string): DesignGuardViolation[] {
  const violations: DesignGuardViolation[] = []
  const normalized = relFile.replace(/\\/g, '/')

  if (normalized.endsWith('.css')) {
    violations.push(
      ...collectRegexViolations(normalized, source, 'css-prefers-color-scheme', CSS_PREFERS_COLOR_SCHEME_RE),
    )
    return violations
  }

  if (normalized.endsWith('.ts') || normalized.endsWith('.tsx')) {
    violations.push(
      ...collectRegexViolations(normalized, source, 'raw-tailwind-palette', RAW_TAILWIND_PALETTE_RE),
    )
    violations.push(
      ...collectRegexViolations(normalized, source, 'arbitrary-text-px', ARBITRARY_TEXT_PX_RE),
    )

    const kind = normalized.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
    const sf = ts.createSourceFile(normalized, source, ts.ScriptTarget.Latest, true, kind)
    const visit = (node: ts.Node) => {
      if (
        ts.isStringLiteral(node) ||
        ts.isNoSubstitutionTemplateLiteral(node) ||
        ts.isTemplateHead(node) ||
        ts.isTemplateMiddle(node) ||
        ts.isTemplateTail(node) ||
        ts.isJsxText(node)
      ) {
        const text = node.text
        const match = RELOAD_PAGE_COPY_RE.exec(text)
        if (match) {
          const { line } = sf.getLineAndCharacterOfPosition(node.getStart(sf))
          violations.push({
            file: normalized,
            rule: 'reload-page-copy',
            line: line + 1,
            match: match[0],
          })
        }
      }
      ts.forEachChild(node, visit)
    }
    visit(sf)
  }

  return violations
}

function walkSourceFiles(rootDir: string, baseDir: string, out: string[] = []): string[] {
  for (const entry of fs.readdirSync(rootDir, { withFileTypes: true })) {
    const full = path.join(rootDir, entry.name)
    if (entry.isDirectory()) {
      if (
        entry.name === '__tests__' ||
        entry.name === 'node_modules' ||
        entry.name === 'dist'
      ) {
        continue
      }
      walkSourceFiles(full, baseDir, out)
      continue
    }
    if (/\.test\.[jt]sx?$/i.test(entry.name) || /\.spec\.[jt]sx?$/i.test(entry.name)) {
      continue
    }
    if (/\.(tsx?|css)$/i.test(entry.name)) {
      out.push(path.relative(baseDir, full).replace(/\\/g, '/'))
    }
  }
  return out.sort()
}

export function evaluateRatchet(
  violations: readonly DesignGuardViolation[],
  allowlist: DesignGuardAllowlist,
): { regressions: string[]; staleEntries: string[] } {
  const counts = new Map<string, Map<DesignGuardRule, DesignGuardViolation[]>>()
  for (const v of violations) {
    let byRule = counts.get(v.file)
    if (!byRule) {
      byRule = new Map()
      counts.set(v.file, byRule)
    }
    const list = byRule.get(v.rule) ?? []
    list.push(v)
    byRule.set(v.rule, list)
  }

  const regressions: string[] = []
  const staleEntries: string[] = []

  const allFiles = new Set<string>([...counts.keys(), ...Object.keys(allowlist)])
  for (const file of [...allFiles].sort()) {
    const allowedRules = allowlist[file] ?? {}
    const foundRules = counts.get(file) ?? new Map<DesignGuardRule, DesignGuardViolation[]>()
    const rules = new Set<DesignGuardRule>([
      ...(Object.keys(allowedRules) as DesignGuardRule[]),
      ...foundRules.keys(),
    ])
    for (const rule of [...rules].sort()) {
      const allowed = allowedRules[rule] ?? 0
      const list = foundRules.get(rule) ?? []
      if (list.length > allowed) {
        const lines = list.map((v) => `${v.file}:${v.line} (${v.match})`).join(', ')
        regressions.push(`[${rule}] ${file}: found ${list.length} > allowed ${allowed} :: ${lines}`)
      } else if (list.length < allowed) {
        staleEntries.push(
          `[${rule}] ${file}: found ${list.length} < allowlist ${allowed} — tighten or remove stale entry in design-guard.allowlist.json`,
        )
      }
    }
  }

  return { regressions, staleEntries }
}

const THIS_DIR = path.dirname(fileURLToPath(import.meta.url))
const FRONTEND_ROOT = path.resolve(THIS_DIR, '../..')
const SRC_ROOT = path.join(FRONTEND_ROOT, 'src')
const ALLOWLIST_PATH = path.join(THIS_DIR, 'design-guard.allowlist.json')

describe('design-guard (Onda 2 / R-36)', () => {
  it('detects synthetic violations across all 4 rules and flags stale allowlist entries', () => {
    const vPalette = scanFileContent('src/Demo.tsx', '<div className="bg-rose-500 text-slate-200" />')
    expect(vPalette.filter((v) => v.rule === 'raw-tailwind-palette')).toHaveLength(2)

    const vCss = scanFileContent('src/demo.css', '@media (prefers-color-scheme: dark) { body { color: #fff; } }')
    expect(vCss.filter((v) => v.rule === 'css-prefers-color-scheme')).toHaveLength(1)

    const vPx = scanFileContent('src/Demo.tsx', '<span className="text-[11px] text-[0.75rem]" />')
    expect(vPx.filter((v) => v.rule === 'arbitrary-text-px')).toHaveLength(2)

    const vCopy = scanFileContent(
      'src/Demo.tsx',
      'const msg = "Por favor recarregue a página"; const el = <p>Please reload this page now</p>',
    )
    expect(vCopy.filter((v) => v.rule === 'reload-page-copy')).toHaveLength(2)

    // Ratchet fails when count > allowed
    const reg = evaluateRatchet(vPalette, {})
    expect(reg.regressions).toHaveLength(1)

    // Ratchet fails when allowlist is stale (count < allowed)
    const stale = evaluateRatchet([], { 'src/Demo.tsx': { 'raw-tailwind-palette': 2 } })
    expect(stale.staleEntries).toHaveLength(1)
  })

  it('enforces strict ratchet across frontend/src against design-guard.allowlist.json', () => {
    const allowlist = JSON.parse(fs.readFileSync(ALLOWLIST_PATH, 'utf-8')) as DesignGuardAllowlist
    const files = walkSourceFiles(SRC_ROOT, FRONTEND_ROOT)
    const violations: DesignGuardViolation[] = []
    for (const rel of files) {
      const content = fs.readFileSync(path.join(FRONTEND_ROOT, rel), 'utf-8')
      violations.push(...scanFileContent(rel, content))
    }

    const { regressions, staleEntries } = evaluateRatchet(violations, allowlist)
    expect(regressions, `New design-guard regressions:\n${regressions.join('\n')}`).toEqual([])
    expect(staleEntries, `Stale design-guard allowlist entries:\n${staleEntries.join('\n')}`).toEqual([])
  })
})
