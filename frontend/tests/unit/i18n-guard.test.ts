import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'

const __filename = fileURLToPath(import.meta.url)
const __dirname = path.dirname(__filename)
const FRONTEND_ROOT = path.resolve(__dirname, '../..')
const LOCALES_ROOT = path.join(FRONTEND_ROOT, 'src', 'i18n', 'locales')

const EXPECTED_NAMESPACES = [
  'common.json',
  'header.json',
  'onboarding.json',
  'orinPc.json',
  'pulse.json',
  'settings.json',
  'themeCss.json',
  'themeEditor.json',
  'themeGallery.json',
  'themeImages.json',
  'themeProposal.json',
] as const

const ONDA3_I18N_TARGETS = [
  'src/components/PulseAvatar',
  'src/components/UpdateBanner.tsx',
  'src/app/WorkspaceShell.tsx',
  'src/app/SessionGate.tsx',
  'src/features/auth',
  'src/features/projects/WorkspaceNavigation.tsx',
  'src/features/onboarding',
  'src/features/mcp/DiscordConnectionPanel.tsx',
  'src/features/settings/hubs',
  'src/features/settings/UnifiedSettingsCenter.tsx',
  'src/features/settings/SettingsShell.tsx',
  'src/features/settings/SettingsNav.tsx',
  'src/features/settings/PreferencesModal.tsx',
  'src/features/settings/DevicesAndKeysSection.tsx',
  'src/features/conversations/header',
  'src/features/pulse',
  'src/features/themes',
  'src/features/conversations/LiveVoiceStage.tsx',
] as const

const VISIBLE_JSX_ATTRIBUTES = new Set(['placeholder', 'aria-label', 'title', 'alt'])

const ALLOWED_PROPER_NOUNS = new Set([
  'Orin',
  'ORIN',
  'Pulse',
  'SOUL.md',
  'JSON',
  'QR',
  'API',
  'URL',
  'CLI',
  'Discord',
  'Ollama',
  'OpenRouter',
  'OpenAI',
  'Anthropic',
  'NVIDIA',
  'OmniRoute',
  'OpenCode',
  'English',
  'Português',
  'Portugues',
  'Workbench',
])

const WORD_RE = /[A-Za-zÀ-ÿ]{2,}/g
const PLACEHOLDER_RE = /\{\{\s*([a-zA-Z0-9_]+)\s*\}\}/g
const EMOJI_RE = /\p{Extended_Pictographic}/u
const RELOAD_PAGE_COPY_RE =
  /\b(reload(ing)?\s+(the|this)\s+page|recarregue\s+a\s+p[áa]gina|atualize\s+a\s+p[áa]gina)\b/i

export type I18nViolation = {
  file: string
  kind: 'jsx-text' | 'jsx-attribute'
  attribute?: string
  line: number
  text: string
}

function flattenCatalog(
  obj: Record<string, unknown>,
  prefix = '',
  out: Record<string, string> = {},
): Record<string, string> {
  for (const [key, value] of Object.entries(obj)) {
    const fullKey = prefix ? `${prefix}.${key}` : key
    if (typeof value === 'string') {
      out[fullKey] = value
    } else if (value && typeof value === 'object' && !Array.isArray(value)) {
      flattenCatalog(value as Record<string, unknown>, fullKey, out)
    } else {
      throw new Error(`Invalid non-string leaf at ${fullKey}`)
    }
  }
  return out
}

function extractPlaceholders(value: string): string[] {
  const names = new Set<string>()
  const re = new RegExp(PLACEHOLDER_RE.source, 'g')
  let match: RegExpExecArray | null
  while ((match = re.exec(value)) !== null) {
    names.add(match[1])
  }
  return Array.from(names).sort()
}

function hasDisallowedVisibleWords(raw: string): boolean {
  const trimmed = raw.trim()
  if (!trimmed) return false
  if (ALLOWED_PROPER_NOUNS.has(trimmed)) return false

  // Strip HTML entities (&gt;, &lt;, &amp;, &nbsp;) and exact proper-noun tokens before checking words.
  let remaining = trimmed.replace(/&(?:gt|lt|amp|nbsp|quot|apos);/gi, ' ')
  for (const noun of ALLOWED_PROPER_NOUNS) {
    const escaped = noun.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
    remaining = remaining.replace(new RegExp(`\\b${escaped}\\b`, 'g'), ' ')
  }
  const words = remaining.match(WORD_RE)
  return Boolean(words && words.length > 0)
}

export function scanI18nFileContent(relFile: string, source: string): I18nViolation[] {
  const normalized = relFile.replace(/\\/g, '/')
  if (!normalized.endsWith('.tsx')) return []

  const violations: I18nViolation[] = []
  const sf = ts.createSourceFile(normalized, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)

  const visit = (node: ts.Node) => {
    if (ts.isJsxText(node)) {
      const text = node.getText(sf).trim()
      if (hasDisallowedVisibleWords(text)) {
        const { line } = sf.getLineAndCharacterOfPosition(node.getStart(sf))
        violations.push({
          file: normalized,
          kind: 'jsx-text',
          line: line + 1,
          text,
        })
      }
    } else if (ts.isJsxAttribute(node)) {
      const attrName = ts.isIdentifier(node.name) ? node.name.text : node.name.getText(sf)
      if (VISIBLE_JSX_ATTRIBUTES.has(attrName) && node.initializer) {
        if (ts.isStringLiteral(node.initializer)) {
          const text = node.initializer.text.trim()
          if (hasDisallowedVisibleWords(text)) {
            const { line } = sf.getLineAndCharacterOfPosition(node.initializer.getStart(sf))
            violations.push({
              file: normalized,
              kind: 'jsx-attribute',
              attribute: attrName,
              line: line + 1,
              text,
            })
          }
        } else if (
          ts.isJsxExpression(node.initializer) &&
          node.initializer.expression &&
          (ts.isStringLiteral(node.initializer.expression) ||
            ts.isNoSubstitutionTemplateLiteral(node.initializer.expression))
        ) {
          const text = node.initializer.expression.text.trim()
          if (hasDisallowedVisibleWords(text)) {
            const { line } = sf.getLineAndCharacterOfPosition(node.initializer.expression.getStart(sf))
            violations.push({
              file: normalized,
              kind: 'jsx-attribute',
              attribute: attrName,
              line: line + 1,
              text,
            })
          }
        }
      }
    }
    ts.forEachChild(node, visit)
  }

  visit(sf)
  return violations
}

function collectTsxFiles(targetRel: string): string[] {
  const abs = path.join(FRONTEND_ROOT, targetRel)
  if (!fs.existsSync(abs)) return []

  const stat = fs.statSync(abs)
  if (stat.isFile()) {
    return abs.endsWith('.tsx') ? [targetRel.replace(/\\/g, '/')] : []
  }

  const out: string[] = []
  const walk = (dir: string) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) {
        if (entry.name === '__tests__' || entry.name === 'node_modules') continue
        walk(full)
      } else if (
        entry.isFile() &&
        entry.name.endsWith('.tsx') &&
        !entry.name.endsWith('.test.tsx') &&
        !entry.name.endsWith('.spec.tsx')
      ) {
        out.push(path.relative(FRONTEND_ROOT, full).replace(/\\/g, '/'))
      }
    }
  }
  walk(abs)
  return out.sort()
}

describe('i18n catalog parity & hygiene', () => {
  it('has identical namespace files in en and pt-BR', () => {
    const enFiles = fs.readdirSync(path.join(LOCALES_ROOT, 'en')).sort()
    const ptFiles = fs.readdirSync(path.join(LOCALES_ROOT, 'pt-BR')).sort()

    expect(enFiles).toEqual([...EXPECTED_NAMESPACES])
    expect(ptFiles).toEqual([...EXPECTED_NAMESPACES])
  })

  it('has 100% key parity, non-empty strings, matching {{placeholders}}, zero emojis, and zero reload-page copy', () => {
    for (const file of EXPECTED_NAMESPACES) {
      const enRaw = JSON.parse(fs.readFileSync(path.join(LOCALES_ROOT, 'en', file), 'utf-8')) as Record<string, unknown>
      const ptRaw = JSON.parse(fs.readFileSync(path.join(LOCALES_ROOT, 'pt-BR', file), 'utf-8')) as Record<string, unknown>

      const enFlat = flattenCatalog(enRaw)
      const ptFlat = flattenCatalog(ptRaw)

      const enKeys = Object.keys(enFlat).sort()
      const ptKeys = Object.keys(ptFlat).sort()

      expect(ptKeys, `Key mismatch in ${file}`).toEqual(enKeys)

      for (const key of enKeys) {
        const enVal = enFlat[key]
        const ptVal = ptFlat[key]

        expect(enVal.trim().length, `Empty en string at ${file}:${key}`).toBeGreaterThan(0)
        expect(ptVal.trim().length, `Empty pt-BR string at ${file}:${key}`).toBeGreaterThan(0)
        expect(EMOJI_RE.test(enVal), `Emoji forbidden in en ${file}:${key}`).toBe(false)
        expect(EMOJI_RE.test(ptVal), `Emoji forbidden in pt-BR ${file}:${key}`).toBe(false)
        expect(RELOAD_PAGE_COPY_RE.test(enVal), `Reload-page copy forbidden in en ${file}:${key}`).toBe(false)
        expect(RELOAD_PAGE_COPY_RE.test(ptVal), `Reload-page copy forbidden in pt-BR ${file}:${key}`).toBe(false)

        expect(
          extractPlaceholders(ptVal),
          `Placeholder mismatch in ${file}:${key}`,
        ).toEqual(extractPlaceholders(enVal))
      }
    }
  })
})

describe('i18n AST guard for Onda 3 modules', () => {
  it('catches hardcoded JsxText and visible JsxAttribute literals in synthetic fixtures', () => {
    const badSource = `
      export function Sample({ t }: { t: (k: string) => string }) {
        return (
          <section title="Settings panel" aria-label={"Close dialog now"}>
            <h1>Welcome to your workspace</h1>
            <input placeholder="Type your message here" />
            <img alt="User avatar picture" src="/a.png" />
            <span>Orin</span>
            <span>SOUL.md</span>
            <button aria-label={t('common.actions.close')}>{t('common.actions.save')}</button>
          </section>
        )
      }
    `
    const violations = scanI18nFileContent('src/features/settings/hubs/Sample.tsx', badSource)
    expect(violations).toHaveLength(5)
    expect(violations.map((v) => `${v.kind}:${v.attribute ?? ''}`)).toEqual([
      'jsx-attribute:title',
      'jsx-attribute:aria-label',
      'jsx-text:',
      'jsx-attribute:placeholder',
      'jsx-attribute:alt',
    ])
  })

  it('allows proper nouns and t(...) expressions cleanly', () => {
    const cleanSource = `
      export function Clean({ t }: { t: (k: string) => string }) {
        return (
          <div aria-label={t('common.a11y.moreOptions')} title="Orin">
            <span>Pulse</span>
            <span>OpenRouter</span>
            <input placeholder={t('header.composer.placeholder')} />
            <button>{t('common.actions.continue')}</button>
          </div>
        )
      }
    `
    expect(scanI18nFileContent('src/components/PulseAvatar/Clean.tsx', cleanSource)).toEqual([])
  })

  it('has zero hardcoded visible JSX strings in existing Onda 3 and Onda 4 target modules', () => {
    const violations: I18nViolation[] = []
    const scannedFiles: string[] = []
    for (const target of ONDA3_I18N_TARGETS) {
      for (const relFile of collectTsxFiles(target)) {
        scannedFiles.push(relFile)
        const source = fs.readFileSync(path.join(FRONTEND_ROOT, relFile), 'utf-8')
        violations.push(...scanI18nFileContent(relFile, source))
      }
    }
    expect(scannedFiles).toContain('src/features/onboarding/OnboardingWizard.tsx')
    expect(scannedFiles).toContain('src/features/pulse/PulseWorkspacePage.tsx')
    expect(scannedFiles).toContain('src/features/pulse/PulseStudioDrawer.tsx')
    expect(scannedFiles).toContain('src/features/pulse/PulseHeroBanner.tsx')
    expect(scannedFiles).toContain('src/features/pulse/PulseInitiativeCard.tsx')
    expect(scannedFiles).toContain('src/features/pulse/PulseInitiativeFeed.tsx')
    expect(scannedFiles).toContain('src/features/pulse/PulseObjectivesPanel.tsx')
    expect(scannedFiles).toContain('src/features/pulse/PulseSelectorBar.tsx')
    expect(scannedFiles).toContain('src/features/pulse/CreatePulseModal.tsx')
    expect(scannedFiles).toContain('src/features/conversations/LiveVoiceStage.tsx')
    expect(scannedFiles.some((file) => file.includes('__tests__'))).toBe(false)
    expect(violations).toEqual([])
  })
})
