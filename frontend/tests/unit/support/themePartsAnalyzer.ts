import fs from 'node:fs'
import path from 'node:path'
import postcss from 'postcss'
import selectorParser from 'postcss-selector-parser'
import ts from 'typescript'
import {
  THEME_PART_NAMES,
  THEME_PART_PROPERTIES,
  type ThemePartName,
  type ThemePartsContract,
} from '../../../src/features/themes/contract/parts'

export type ButtonClassKind =
  | 'missing'
  | 'dynamic-no-literal'
  | 'literal'
  | 'dynamic-with-literal'

export interface ExtractedButton {
  readonly file: string
  readonly line: number
  readonly tagName: 'button' | 'motion.button'
  readonly classKind: ButtonClassKind
  readonly literalClasses: readonly string[]
  readonly rawExpression: string | null
}

export type ButtonExceptionCategory = 'missing-class' | 'dynamic-no-literal' | 'unmapped-class'

export type ButtonClassification =
  | { readonly status: 'part'; readonly part: ThemePartName; readonly matchedSelector: string }
  | { readonly status: 'neutral'; readonly family: string; readonly matchedSelector: string }
  | { readonly status: 'protected'; readonly family: string; readonly matchedSelector: string }
  | { readonly status: 'ambiguous'; readonly parts: readonly string[] }
  | { readonly status: 'exception'; readonly category: ButtonExceptionCategory }

export interface ClassifiedButton {
  readonly button: ExtractedButton
  readonly classification: ButtonClassification
}

export type ButtonExceptionsAllowlist = Record<
  string,
  Partial<Record<ButtonExceptionCategory, number>>
>

export type SpecificityTuple = readonly [number, number, number]

export interface SpecificityMatch {
  readonly file: string
  readonly line: number
  readonly selector: string
  readonly part: ThemePartName
  readonly contractSelector: string
  readonly specificity: SpecificityTuple
}

export interface MaxSpecificityResult {
  readonly maxSpecificity: SpecificityTuple
  readonly formatted: string
  readonly offenders: readonly SpecificityMatch[]
}

export interface CssSourceInput {
  readonly file: string
  readonly content: string
}

const CLASS_HELPER_NAMES = new Set([
  'cn',
  'clsx',
  'cx',
  'classNames',
  'classnames',
  'twMerge',
])

const VALID_CSS_CLASS_RE = /^[a-zA-Z_-][a-zA-Z0-9_-]*$/

const TAILWIND_UTILITY_RE =
  /^(?:(?:sm|md|lg|xl|2xl|hover|focus|focus-visible|active|disabled|group-hover|dark):)*(?:flex|inline-flex|grid|inline-grid|block|inline-block|inline|hidden|contents|relative|absolute|fixed|sticky|static|inset(?:-[xy])?-[\w./[\]-]+|(?:top|right|bottom|left)-[\w./[\]-]+|z-[\w[\]-]+|items-[\w-]+|justify-[\w-]+|self-[\w-]+|place-[\w-]+|content-[\w-]+|gap(?:-[xy])?-[\w./[\]-]+|space-[xy]-[\w./[\]-]+|p[xytrbl]?-[\w./[\]-]+|m[xytrbl]?-[\w./[\]-]+|w-[\w./[\]-]+|h-[\w./[\]-]+|min-[wh]-[\w./[\]-]+|max-[wh]-[\w./[\]-]+|size-[\w./[\]-]+|shrink(?:-\d+)?|grow(?:-\d+)?|flex-(?:1|auto|initial|none|row|col|wrap|nowrap)|truncate|whitespace-[\w-]+|break-[\w-]+|overflow(?:-[xy])?-[\w-]+|rounded(?:-[\w[\]-]+)?|border(?:-[\w./[\]-]+)?|bg-[\w./[\]-]+|text-[\w./[\]-]+|font-[\w-]+|leading-[\w./[\]-]+|tracking-[\w-]+|opacity-\d+|shadow(?:-[\w[\]-]+)?|ring(?:-[\w./[\]-]+)?|outline(?:-[\w-]+)?|cursor-[\w-]+|select-[\w-]+|pointer-events-[\w-]+|transition(?:-[\w-]+)?|duration-\d+|ease-[\w-]+|animate-[\w-]+|sr-only|not-sr-only|uppercase|lowercase|capitalize|normal-case|underline|no-underline|line-through|italic|not-italic|tabular-nums|antialiased|align-[\w-]+|object-[\w-]+|aspect-[\w/]+|col-span-\d+|row-span-\d+|grid-cols-\d+|order-\d+|fill-[\w-]+|stroke-[\w-]+)$/

const FORBIDDEN_BASE_SELECTOR_RE =
  /(?:--danger\b|--destructive\b|--error\b|--disabled\b|\.is-active\b|\.is-selected\b|\.is-disabled\b|:disabled\b|\[aria-pressed|\[aria-selected)/

export function isTailwindUtilityClass(className: string): boolean {
  return TAILWIND_UTILITY_RE.test(className)
}

export function walkProductionFiles(
  srcRoot: string,
  baseDir: string,
  extension: '.tsx' | '.ts' | '.css',
  out: string[] = [],
): string[] {
  for (const entry of fs.readdirSync(srcRoot, { withFileTypes: true })) {
    const full = path.join(srcRoot, entry.name)
    if (entry.isDirectory()) {
      if (
        entry.name === '__tests__' ||
        entry.name === 'node_modules' ||
        entry.name === 'dist'
      ) {
        continue
      }
      walkProductionFiles(full, baseDir, extension, out)
      continue
    }
    if (/\.test\.[jt]sx?$/i.test(entry.name) || /\.spec\.[jt]sx?$/i.test(entry.name)) {
      continue
    }
    if (entry.name.toLowerCase().endsWith(extension)) {
      out.push(path.relative(baseDir, full).split(path.sep).join('/'))
    }
  }
  return out.sort()
}

export function collectCssClasses(cssInputs: readonly CssSourceInput[]): Map<string, Set<string>> {
  const classes = new Map<string, Set<string>>()
  for (const input of cssInputs) {
    const root = postcss.parse(input.content, { from: input.file })
    root.walkRules((rule) => {
      if (rule.parent && rule.parent.type === 'atrule' && /keyframes$/i.test(rule.parent.name)) {
        return
      }
      selectorParser((selectors) => {
        selectors.walkClasses((cls) => {
          let files = classes.get(cls.value)
          if (!files) {
            files = new Set<string>()
            classes.set(cls.value, files)
          }
          files.add(input.file)
        })
      }).processSync(rule.selector)
    })
  }
  return classes
}

function collectTokensFromText(text: string, out: Set<string>): void {
  for (const token of text.split(/\s+/)) {
    if (token && VALID_CSS_CLASS_RE.test(token)) {
      out.add(token)
    }
  }
}

export function collectTsxClassesFromSource(relFile: string, source: string): Set<string> {
  const classes = new Set<string>()
  const sf = ts.createSourceFile(relFile, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const stringLiteralsInFile = new Set<string>()
  const dynamicPrefixes: string[] = []

  const visit = (node: ts.Node): void => {
    // Text that can never be a class: imports and attributes such as data-testid or aria-label, which often repeat
    // the class name and would keep a removed selector alive.
    if (ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) return
    if (ts.isJsxAttribute(node) && !/class/i.test(node.name.getText(sf)) && !(node.initializer && ts.isJsxExpression(node.initializer))) return
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
      const value = node.text.trim()
      if (value && VALID_CSS_CLASS_RE.test(value)) {
        stringLiteralsInFile.add(value)
      }
      collectTokensFromText(node.text, classes)
    } else if (ts.isTemplateExpression(node)) {
      const segments: string[] = [node.head.text]
      for (const span of node.templateSpans) {
        const lastToken = segments[segments.length - 1]?.split(/\s+/).pop() ?? ''
        if (lastToken && /(?:--|-|__|_)$/.test(lastToken)) {
          dynamicPrefixes.push(lastToken)
        }
        segments.push(' __DYN__ ')
        segments.push(span.literal.text)
      }
      for (const token of segments.join('').split(/\s+/)) {
        if (token && !token.includes('__DYN__') && VALID_CSS_CLASS_RE.test(token)) {
          classes.add(token)
        }
      }
    }
    ts.forEachChild(node, visit)
  }

  visit(sf)

  // Resolve dynamic modifier prefixes like `bubble--${item.role}` against string literals in the same file.
  for (const prefix of dynamicPrefixes) {
    for (const lit of stringLiteralsInFile) {
      const combined = `${prefix}${lit}`
      if (VALID_CSS_CLASS_RE.test(combined)) {
        classes.add(combined)
      }
    }
  }

  return classes
}

export function collectTsxClasses(
  tsxInputs: ReadonlyArray<{ readonly file: string; readonly content: string }>,
): Set<string> {
  const all = new Set<string>()
  for (const input of tsxInputs) {
    for (const cls of collectTsxClassesFromSource(input.file, input.content)) {
      all.add(cls)
    }
  }
  return all
}

export interface ParsedContractSelector {
  readonly raw: string
  readonly subjectClasses: readonly string[]
  readonly ancestorClasses: readonly string[]
  readonly allClasses: readonly string[]
  readonly hasId: boolean
  readonly hasUniversal: boolean
  readonly hasCombinator: boolean
  readonly compoundCount: number
}

export function parseContractSelector(rawSelector: string): ParsedContractSelector {
  const subjectClasses: string[] = []
  const ancestorClasses: string[] = []
  const allClasses: string[] = []
  let hasId = false
  let hasUniversal = false
  let hasCombinator = false
  let compoundCount = 1

  selectorParser((root) => {
    const first = root.nodes[0]
    if (!first || first.type !== 'selector') return
    const compounds: selectorParser.Node[][] = [[]]
    for (const node of first.nodes) {
      if (node.type === 'combinator') {
        hasCombinator = true
        compounds.push([])
      } else {
        compounds[compounds.length - 1].push(node)
      }
    }
    compoundCount = compounds.length

    compounds.forEach((compound, index) => {
      const isSubject = index === compounds.length - 1
      for (const node of compound) {
        if (node.type === 'class') {
          allClasses.push(node.value)
          if (isSubject) {
            subjectClasses.push(node.value)
          } else {
            ancestorClasses.push(node.value)
          }
        } else if (node.type === 'id') {
          hasId = true
        } else if (node.type === 'universal') {
          hasUniversal = true
        }
      }
    })
  }).processSync(rawSelector)

  return {
    raw: rawSelector,
    subjectClasses,
    ancestorClasses,
    allClasses,
    hasId,
    hasUniversal,
    hasCombinator,
    compoundCount,
  }
}

function collectLocalClassVariables(sf: ts.SourceFile): Map<string, ts.Expression> {
  const counts = new Map<string, number>()
  const exprs = new Map<string, ts.Expression>()

  const visit = (node: ts.Node): void => {
    if (ts.isVariableDeclaration(node) && ts.isIdentifier(node.name) && node.initializer) {
      const name = node.name.text
      counts.set(name, (counts.get(name) ?? 0) + 1)
      exprs.set(name, node.initializer)
    }
    ts.forEachChild(node, visit)
  }
  visit(sf)

  const unique = new Map<string, ts.Expression>()
  for (const [name, count] of counts.entries()) {
    if (count === 1) {
      const expr = exprs.get(name)
      if (expr) unique.set(name, expr)
    }
  }
  return unique
}

interface ExtractionAccumulator {
  readonly literals: string[]
  dynamic: boolean
  readonly visitedVars: Set<string>
}

function extractClassNamesFromExpression(
  node: ts.Expression | undefined,
  acc: ExtractionAccumulator,
  localVars: ReadonlyMap<string, ts.Expression>,
  fileStringLiterals: ReadonlySet<string>,
): void {
  if (!node) return

  if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
    for (const token of node.text.split(/\s+/).filter(Boolean)) {
      acc.literals.push(token)
    }
    return
  }

  if (ts.isTemplateExpression(node)) {
    acc.dynamic = true
    const parts: string[] = [node.head.text]
    for (const span of node.templateSpans) {
      const before = parts[parts.length - 1] ?? ''
      const prefix = before.split(/\s+/).pop() ?? ''
      parts.push(' __DYN__ ')
      const subAcc: ExtractionAccumulator = {
        literals: [],
        dynamic: false,
        visitedVars: acc.visitedVars,
      }
      extractClassNamesFromExpression(span.expression, subAcc, localVars, fileStringLiterals)
      if (prefix && /(?:--|-|__|_)$/.test(prefix)) {
        for (const lit of subAcc.literals) {
          acc.literals.push(`${prefix}${lit}`)
        }
      } else {
        for (const lit of subAcc.literals) {
          acc.literals.push(lit)
        }
      }
      parts.push(span.literal.text)
    }
    for (const token of parts.join('').split(/\s+/).filter(Boolean)) {
      if (!token.includes('__DYN__')) {
        acc.literals.push(token)
      }
    }
    return
  }

  if (ts.isParenthesizedExpression(node) || ts.isAsExpression(node) || ts.isNonNullExpression(node)) {
    extractClassNamesFromExpression(node.expression, acc, localVars, fileStringLiterals)
    return
  }

  if (ts.isConditionalExpression(node)) {
    acc.dynamic = true
    extractClassNamesFromExpression(node.whenTrue, acc, localVars, fileStringLiterals)
    extractClassNamesFromExpression(node.whenFalse, acc, localVars, fileStringLiterals)
    return
  }

  if (ts.isBinaryExpression(node)) {
    acc.dynamic = true
    if (node.operatorToken.kind === ts.SyntaxKind.PlusToken) {
      extractClassNamesFromExpression(node.left, acc, localVars, fileStringLiterals)
      extractClassNamesFromExpression(node.right, acc, localVars, fileStringLiterals)
    } else if (node.operatorToken.kind === ts.SyntaxKind.AmpersandAmpersandToken) {
      extractClassNamesFromExpression(node.right, acc, localVars, fileStringLiterals)
    } else if (
      node.operatorToken.kind === ts.SyntaxKind.BarBarToken ||
      node.operatorToken.kind === ts.SyntaxKind.QuestionQuestionToken
    ) {
      extractClassNamesFromExpression(node.left, acc, localVars, fileStringLiterals)
      extractClassNamesFromExpression(node.right, acc, localVars, fileStringLiterals)
    }
    return
  }

  if (ts.isArrayLiteralExpression(node)) {
    acc.dynamic = true
    for (const el of node.elements) {
      if (ts.isSpreadElement(el)) {
        extractClassNamesFromExpression(el.expression, acc, localVars, fileStringLiterals)
      } else {
        extractClassNamesFromExpression(el, acc, localVars, fileStringLiterals)
      }
    }
    return
  }

  if (ts.isObjectLiteralExpression(node)) {
    acc.dynamic = true
    for (const prop of node.properties) {
      if (ts.isPropertyAssignment(prop)) {
        if (ts.isStringLiteral(prop.name) || ts.isIdentifier(prop.name)) {
          for (const token of prop.name.text.split(/\s+/).filter(Boolean)) {
            acc.literals.push(token)
          }
        }
      }
    }
    return
  }

  if (ts.isCallExpression(node)) {
    acc.dynamic = true
    if (ts.isIdentifier(node.expression) && CLASS_HELPER_NAMES.has(node.expression.text)) {
      for (const arg of node.arguments) {
        extractClassNamesFromExpression(arg, acc, localVars, fileStringLiterals)
      }
      return
    }
    if (ts.isPropertyAccessExpression(node.expression)) {
      const method = node.expression.name.text
      if (method === 'join' || method === 'filter' || method === 'trim') {
        extractClassNamesFromExpression(
          node.expression.expression,
          acc,
          localVars,
          fileStringLiterals,
        )
        return
      }
    }
    return
  }

  if (ts.isIdentifier(node)) {
    acc.dynamic = true
    const varName = node.text
    if (!acc.visitedVars.has(varName)) {
      const target = localVars.get(varName)
      if (target) {
        acc.visitedVars.add(varName)
        extractClassNamesFromExpression(target, acc, localVars, fileStringLiterals)
      }
    }
    return
  }

  acc.dynamic = true
}

export function extractButtonsFromSource(relFile: string, source: string): ExtractedButton[] {
  const normalized = relFile.replace(/\\/g, '/')
  const sf = ts.createSourceFile(normalized, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const localVars = collectLocalClassVariables(sf)
  const fileStringLiterals = new Set<string>()
  const buttons: ExtractedButton[] = []

  const visit = (node: ts.Node): void => {
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      const tagName = node.tagName.getText(sf)
      if (tagName === 'button' || tagName === 'motion.button') {
        const line = sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1
        const classAttr = node.attributes.properties.find(
          (prop): prop is ts.JsxAttribute =>
            ts.isJsxAttribute(prop) && ts.isIdentifier(prop.name) && prop.name.text === 'className',
        )

        if (!classAttr || !classAttr.initializer) {
          buttons.push({
            file: normalized,
            line,
            tagName,
            classKind: 'missing',
            literalClasses: [],
            rawExpression: null,
          })
        } else {
          const acc: ExtractionAccumulator = {
            literals: [],
            dynamic: false,
            visitedVars: new Set<string>(),
          }
          if (ts.isStringLiteral(classAttr.initializer)) {
            extractClassNamesFromExpression(
              classAttr.initializer,
              acc,
              localVars,
              fileStringLiterals,
            )
          } else if (ts.isJsxExpression(classAttr.initializer)) {
            extractClassNamesFromExpression(
              classAttr.initializer.expression,
              acc,
              localVars,
              fileStringLiterals,
            )
          }
          const uniqueLiterals = [...new Set(acc.literals)]
          const rawExpression = classAttr.initializer.getText(sf)
          let classKind: ButtonClassKind
          if (uniqueLiterals.length === 0) {
            classKind = acc.dynamic ? 'dynamic-no-literal' : 'missing'
          } else {
            classKind = acc.dynamic ? 'dynamic-with-literal' : 'literal'
          }

          buttons.push({
            file: normalized,
            line,
            tagName,
            classKind,
            literalClasses: uniqueLiterals,
            rawExpression,
          })
        }
      }
    }
    ts.forEachChild(node, visit)
  }

  visit(sf)
  return buttons
}

function matchesSelectorClasses(
  elementClasses: ReadonlySet<string>,
  parsed: ParsedContractSelector,
): boolean {
  if (parsed.subjectClasses.length === 0) return false
  return parsed.subjectClasses.every((cls) => elementClasses.has(cls))
}

interface CompiledMatcher {
  readonly kind: 'part' | 'neutral' | 'protected'
  readonly name: string
  readonly parsed: ParsedContractSelector
}

function compileMatchers(contract: ThemePartsContract): {
  protectedMatchers: CompiledMatcher[]
  neutralMatchers: CompiledMatcher[]
  partMatchers: CompiledMatcher[]
} {
  const protectedMatchers: CompiledMatcher[] = []
  for (const [family, def] of Object.entries(contract.protected ?? {})) {
    for (const sel of def.selectors) {
      protectedMatchers.push({
        kind: 'protected',
        name: family,
        parsed: parseContractSelector(sel),
      })
    }
  }

  const neutralMatchers: CompiledMatcher[] = []
  for (const [family, def] of Object.entries(contract.neutral ?? {})) {
    for (const sel of def.selectors) {
      neutralMatchers.push({
        kind: 'neutral',
        name: family,
        parsed: parseContractSelector(sel),
      })
    }
  }

  const partMatchers: CompiledMatcher[] = []
  for (const partName of THEME_PART_NAMES) {
    const def = contract.parts[partName]
    if (!def) continue
    for (const sel of def.selectors) {
      partMatchers.push({
        kind: 'part',
        name: partName,
        parsed: parseContractSelector(sel),
      })
    }
    for (const variant of Object.values(def.variants ?? {})) {
      for (const sel of variant.selectors) {
        partMatchers.push({
          kind: 'part',
          name: partName,
          parsed: parseContractSelector(sel),
        })
      }
    }
  }

  return { protectedMatchers, neutralMatchers, partMatchers }
}

export function classifyButtons(
  buttons: readonly ExtractedButton[],
  contract: ThemePartsContract,
): ClassifiedButton[] {
  const { protectedMatchers, neutralMatchers, partMatchers } = compileMatchers(contract)

  return buttons.map((button) => {
    if (button.classKind === 'missing') {
      return {
        button,
        classification: { status: 'exception', category: 'missing-class' },
      }
    }
    if (button.classKind === 'dynamic-no-literal') {
      return {
        button,
        classification: { status: 'exception', category: 'dynamic-no-literal' },
      }
    }

    const classSet = new Set(button.literalClasses)

    for (const matcher of protectedMatchers) {
      if (matchesSelectorClasses(classSet, matcher.parsed)) {
        return {
          button,
          classification: {
            status: 'protected',
            family: matcher.name,
            matchedSelector: matcher.parsed.raw,
          },
        }
      }
    }

    const matchedNeutral = new Map<string, string>()
    for (const matcher of neutralMatchers) {
      if (matchesSelectorClasses(classSet, matcher.parsed)) {
        if (!matchedNeutral.has(matcher.name)) {
          matchedNeutral.set(matcher.name, matcher.parsed.raw)
        }
      }
    }

    // A danger class next to a part class (`.workspace-folder__risk-action.session-context-popover__btn`) keeps the
    // button out of the themed parts: what the danger class says matters more than the shape it shares.
    const danger = matchedNeutral.get('status-and-danger')
    if (danger && matchedNeutral.size === 1) {
      return {
        button,
        classification: { status: 'neutral', family: 'status-and-danger', matchedSelector: danger },
      }
    }

    const matchedParts = new Map<ThemePartName, string>()
    for (const matcher of partMatchers) {
      if (matchesSelectorClasses(classSet, matcher.parsed)) {
        const partName = matcher.name as ThemePartName
        if (!matchedParts.has(partName)) {
          matchedParts.set(partName, matcher.parsed.raw)
        }
      }
    }

    if (matchedNeutral.size > 0 && matchedParts.size > 0) {
      return {
        button,
        classification: {
          status: 'ambiguous',
          parts: [
            ...matchedParts.keys(),
            ...[...matchedNeutral.keys()].map((family) => `neutral:${family}`),
          ].sort(),
        },
      }
    }

    if (matchedNeutral.size > 0) {
      if (matchedNeutral.size === 1) {
        const [family, matchedSelector] = [...matchedNeutral.entries()][0]
        return {
          button,
          classification: { status: 'neutral', family, matchedSelector },
        }
      }
      return {
        button,
        classification: {
          status: 'ambiguous',
          parts: [...matchedNeutral.keys()].map((family) => `neutral:${family}`).sort(),
        },
      }
    }

    if (matchedParts.size === 0) {
      return {
        button,
        classification: { status: 'exception', category: 'unmapped-class' },
      }
    }

    if (matchedParts.size === 1) {
      const [part, matchedSelector] = [...matchedParts.entries()][0]
      return {
        button,
        classification: { status: 'part', part, matchedSelector },
      }
    }

    // Resolve explicit parent -> child hierarchy (e.g., button -> button-primary).
    const remaining = new Map(matchedParts)
    for (const candidate of matchedParts.keys()) {
      const parent = contract.parts[candidate]?.extends
      if (parent && remaining.has(parent)) {
        remaining.delete(parent)
      }
    }

    if (remaining.size === 1) {
      const [part, matchedSelector] = [...remaining.entries()][0]
      return {
        button,
        classification: { status: 'part', part, matchedSelector },
      }
    }

    return {
      button,
      classification: { status: 'ambiguous', parts: [...remaining.keys()].sort() },
    }
  })
}

export function evaluateButtonExceptionsRatchet(
  classified: readonly ClassifiedButton[],
  allowlist: ButtonExceptionsAllowlist,
): { regressions: string[]; staleEntries: string[]; ambiguous: string[] } {
  const counts = new Map<string, Map<ButtonExceptionCategory, ExtractedButton[]>>()
  const ambiguous: string[] = []

  for (const item of classified) {
    if (item.classification.status === 'ambiguous') {
      ambiguous.push(
        `${item.button.file}:${item.button.line} matches multiple parts [${item.classification.parts.join(', ')}] (${item.button.literalClasses.join(' ')})`,
      )
      continue
    }
    if (item.classification.status !== 'exception') continue

    let byCat = counts.get(item.button.file)
    if (!byCat) {
      byCat = new Map()
      counts.set(item.button.file, byCat)
    }
    const list = byCat.get(item.classification.category) ?? []
    list.push(item.button)
    byCat.set(item.classification.category, list)
  }

  const regressions: string[] = []
  const staleEntries: string[] = []

  const allFiles = new Set<string>([...counts.keys(), ...Object.keys(allowlist)])
  for (const file of [...allFiles].sort()) {
    const allowedCats = allowlist[file] ?? {}
    const foundCats = counts.get(file) ?? new Map<ButtonExceptionCategory, ExtractedButton[]>()
    const categories = new Set<ButtonExceptionCategory>([
      ...(Object.keys(allowedCats) as ButtonExceptionCategory[]),
      ...foundCats.keys(),
    ])
    for (const category of [...categories].sort()) {
      const allowed = allowedCats[category] ?? 0
      const list = foundCats.get(category) ?? []
      if (list.length > allowed) {
        const details = list
          .map(
            (b) =>
              `${b.file}:${b.line} (${b.literalClasses.join(' ') || b.rawExpression || 'no-class'})`,
          )
          .join(', ')
        regressions.push(
          `[${category}] ${file}: found ${list.length} > allowed ${allowed} :: ${details}`,
        )
      } else if (list.length < allowed) {
        staleEntries.push(
          `[${category}] ${file}: found ${list.length} < allowlist ${allowed} — update themeParts.exceptions.json`,
        )
      }
    }
  }

  return { regressions, staleEntries, ambiguous }
}

export function validateContractStructure(contract: ThemePartsContract): string[] {
  const errors: string[] = []

  if (contract.version !== 1) {
    errors.push(`Expected contract.version === 1, got ${String(contract.version)}`)
  }

  const partKeys = Object.keys(contract.parts).sort()
  const expectedKeys = [...THEME_PART_NAMES].sort()
  const expectedKeySet: ReadonlySet<string> = new Set(expectedKeys)
  if (JSON.stringify(partKeys) !== JSON.stringify(expectedKeys)) {
    const missing = expectedKeys.filter((k) => !partKeys.includes(k))
    const extra = partKeys.filter((k) => !expectedKeySet.has(k))
    errors.push(`Parts mismatch: missing=[${missing.join(', ')}], extra=[${extra.join(', ')}]`)
  }

  const validProps = new Set<string>(THEME_PART_PROPERTIES)
  const selectorOwner = new Map<string, string>()

  for (const partName of THEME_PART_NAMES) {
    const def = contract.parts[partName]
    if (!def) continue

    if (!Array.isArray(def.selectors) || def.selectors.length === 0) {
      errors.push(`Part "${partName}" must define at least one selector`)
    }
    if (!Array.isArray(def.properties) || def.properties.length === 0) {
      errors.push(`Part "${partName}" must define at least one property`)
    }
    for (const prop of def.properties ?? []) {
      if (!validProps.has(prop)) {
        errors.push(`Part "${partName}" has unknown property "${prop}"`)
      }
    }
    if (def.extends !== undefined && !expectedKeySet.has(def.extends)) {
      errors.push(`Part "${partName}" extends unknown part "${def.extends}"`)
    }

    const allPartSelectors = [
      ...def.selectors,
      ...Object.values(def.variants ?? {}).flatMap((v) => v.selectors),
    ]

    for (const sel of allPartSelectors) {
      if (def.preserved.includes(sel)) {
        errors.push(`Part "${partName}" selector "${sel}" is both a base and a preserved selector`)
      }
      if (FORBIDDEN_BASE_SELECTOR_RE.test(sel)) {
        errors.push(
          `Part "${partName}" selector "${sel}" belongs in preserved/states, not base selectors`,
        )
      }
      const parsed = parseContractSelector(sel)
      if (parsed.hasId || parsed.hasUniversal) {
        errors.push(`Part "${partName}" selector "${sel}" must not use IDs or universal selector`)
      }
      if (parsed.allClasses.length === 0) {
        errors.push(`Part "${partName}" selector "${sel}" must contain at least one class`)
      }
      if (parsed.compoundCount > 2) {
        errors.push(`Part "${partName}" selector "${sel}" is too deeply nested (max 2 compounds)`)
      }
      for (const cls of parsed.allClasses) {
        if (isTailwindUtilityClass(cls)) {
          errors.push(`Part "${partName}" selector "${sel}" contains Tailwind utility "${cls}"`)
        }
      }

      const prevOwner = selectorOwner.get(sel)
      if (prevOwner && prevOwner !== partName) {
        errors.push(`Selector "${sel}" is duplicated across "${prevOwner}" and "${partName}"`)
      } else {
        selectorOwner.set(sel, partName)
      }
    }
  }

  const neutralEntries = Object.entries(contract.neutral ?? {})
  if (neutralEntries.length === 0) {
    errors.push('Contract must define at least one neutral surface family')
  }
  const neutralOwner = new Map<string, string>()

  for (const [family, def] of neutralEntries) {
    if (!def.reason || !def.reason.trim()) {
      errors.push(`Neutral family "${family}" must include a non-empty reason`)
    }
    if (!Array.isArray(def.selectors) || def.selectors.length === 0) {
      errors.push(`Neutral family "${family}" must list at least one selector`)
    }
    for (const sel of def.selectors ?? []) {
      if (FORBIDDEN_BASE_SELECTOR_RE.test(sel)) {
        errors.push(
          `Neutral family "${family}" selector "${sel}" belongs in preserved/states, not base selectors`,
        )
      }
      const parsed = parseContractSelector(sel)
      if (parsed.hasId || parsed.hasUniversal) {
        errors.push(
          `Neutral family "${family}" selector "${sel}" must not use IDs or universal selector`,
        )
      }
      if (parsed.allClasses.length === 0) {
        errors.push(`Neutral family "${family}" selector "${sel}" must contain at least one class`)
      }
      if (parsed.compoundCount > 2) {
        errors.push(
          `Neutral family "${family}" selector "${sel}" is too deeply nested (max 2 compounds)`,
        )
      }
      for (const cls of parsed.allClasses) {
        if (isTailwindUtilityClass(cls)) {
          errors.push(
            `Neutral family "${family}" selector "${sel}" contains Tailwind utility "${cls}"`,
          )
        }
      }
      const partOwner = selectorOwner.get(sel)
      if (partOwner) {
        errors.push(
          `Neutral selector "${sel}" (family "${family}") must not also be mapped in part "${partOwner}"`,
        )
      }
      const prevNeutral = neutralOwner.get(sel)
      if (prevNeutral) {
        errors.push(
          `Neutral selector "${sel}" is duplicated across neutral families "${prevNeutral}" and "${family}"`,
        )
      } else {
        neutralOwner.set(sel, family)
      }
    }
  }

  const protectedOwner = new Map<string, string>()
  for (const [family, def] of Object.entries(contract.protected ?? {})) {
    if (!def.reason || !def.reason.trim()) {
      errors.push(`Protected family "${family}" must include a non-empty reason`)
    }
    if (!Array.isArray(def.selectors) || def.selectors.length === 0) {
      errors.push(`Protected family "${family}" must list at least one selector`)
    }
    for (const sel of def.selectors ?? []) {
      const partOwner = selectorOwner.get(sel)
      if (partOwner) {
        errors.push(
          `Protected selector "${sel}" (family "${family}") must not also be mapped in part "${partOwner}"`,
        )
      }
      const neutralFamily = neutralOwner.get(sel)
      if (neutralFamily) {
        errors.push(
          `Protected selector "${sel}" (family "${family}") must not also be mapped in neutral family "${neutralFamily}"`,
        )
      }
      const prevProtected = protectedOwner.get(sel)
      if (prevProtected) {
        errors.push(
          `Protected selector "${sel}" is duplicated across protected families "${prevProtected}" and "${family}"`,
        )
      } else {
        protectedOwner.set(sel, family)
      }
      const parsed = parseContractSelector(sel)
      if (parsed.hasId || parsed.hasUniversal) {
        errors.push(
          `Protected family "${family}" selector "${sel}" must not use IDs or universal selector`,
        )
      }
      if (parsed.allClasses.length === 0) {
        errors.push(
          `Protected family "${family}" selector "${sel}" must contain at least one class`,
        )
      }
      if (parsed.compoundCount > 2) {
        errors.push(
          `Protected family "${family}" selector "${sel}" is too deeply nested (max 2 compounds)`,
        )
      }
      for (const cls of parsed.allClasses) {
        if (isTailwindUtilityClass(cls)) {
          errors.push(
            `Protected family "${family}" selector "${sel}" contains Tailwind utility "${cls}"`,
          )
        }
      }
    }
  }

  return errors
}

function compareSpecificity(a: SpecificityTuple, b: SpecificityTuple): number {
  if (a[0] !== b[0]) return a[0] - b[0]
  if (a[1] !== b[1]) return a[1] - b[1]
  return a[2] - b[2]
}

function maxSpecificityOfList(selectors: readonly selectorParser.Selector[]): SpecificityTuple {
  let max: SpecificityTuple = [0, 0, 0]
  for (const sel of selectors) {
    const spec = calculateSelectorSpecificity(sel)
    if (compareSpecificity(spec, max) > 0) {
      max = spec
    }
  }
  return max
}

const PSEUDO_ELEMENTS_SINGLE_COLON = new Set([
  ':before',
  ':after',
  ':first-line',
  ':first-letter',
])

export function calculateSelectorSpecificity(selector: selectorParser.Selector): SpecificityTuple {
  let a = 0
  let b = 0
  let c = 0

  for (const node of selector.nodes) {
    if (node.type === 'id') {
      a += 1
    } else if (node.type === 'class' || node.type === 'attribute') {
      b += 1
    } else if (node.type === 'tag') {
      c += 1
    } else if (node.type === 'pseudo') {
      const lower = node.value.toLowerCase()
      if (lower.startsWith('::') || PSEUDO_ELEMENTS_SINGLE_COLON.has(lower)) {
        c += 1
      } else if (lower === ':where') {
        // :where() always contributes (0, 0, 0)
      } else if (lower === ':is' || lower === ':not' || lower === ':has' || lower === ':matches' || lower === ':-webkit-any' || lower === ':-moz-any') {
        const inner = maxSpecificityOfList(node.nodes as selectorParser.Selector[])
        a += inner[0]
        b += inner[1]
        c += inner[2]
      } else if (lower === ':nth-child' || lower === ':nth-last-child') {
        b += 1
        // Handle `An+B of S` if selector arguments exist
        const ofIndex = node.nodes.findIndex(
          (sub) => sub.toString().trim().toLowerCase().startsWith('of '),
        )
        if (ofIndex >= 0) {
          const rest = node.nodes
            .slice(ofIndex)
            .map((n) => n.toString())
            .join(',')
            .replace(/^of\s+/i, '')
          const inner = computeSelectorStringSpecificity(rest)
          a += inner[0]
          b += inner[1]
          c += inner[2]
        }
      } else {
        b += 1
      }
    }
  }

  return [a, b, c]
}

export function computeSelectorStringSpecificity(selectorText: string): SpecificityTuple {
  let max: SpecificityTuple = [0, 0, 0]
  selectorParser((root) => {
    for (const sel of root.nodes) {
      if (sel.type === 'selector') {
        const spec = calculateSelectorSpecificity(sel)
        if (compareSpecificity(spec, max) > 0) {
          max = spec
        }
      }
    }
  }).processSync(selectorText)
  return max
}

function extractSubjectAndAncestorClasses(selector: selectorParser.Selector): {
  subjectClasses: Set<string>
  ancestorClasses: Set<string>
} {
  const compounds: selectorParser.Node[][] = [[]]
  for (const node of selector.nodes) {
    if (node.type === 'combinator') {
      compounds.push([])
    } else {
      compounds[compounds.length - 1].push(node)
    }
  }

  const subjectClasses = new Set<string>()
  const ancestorClasses = new Set<string>()

  const collectFromNodes = (nodes: readonly selectorParser.Node[], target: Set<string>): void => {
    for (const node of nodes) {
      if (node.type === 'class') {
        target.add(node.value)
      } else if (node.type === 'pseudo') {
        const lower = node.value.toLowerCase()
        if (lower === ':is' || lower === ':where') {
          for (const inner of node.nodes) {
            if (inner.type === 'selector') {
              collectFromNodes(inner.nodes, target)
            }
          }
        }
      }
    }
  }

  compounds.forEach((compound, index) => {
    const isSubject = index === compounds.length - 1
    collectFromNodes(compound, isSubject ? subjectClasses : ancestorClasses)
  })

  return { subjectClasses, ancestorClasses }
}

function ruleSelectorHitsContractSelector(
  ruleSelector: selectorParser.Selector,
  contractSelector: ParsedContractSelector,
): boolean {
  if (contractSelector.subjectClasses.length === 0) return false
  const { subjectClasses, ancestorClasses } = extractSubjectAndAncestorClasses(ruleSelector)
  const subjectMatches = contractSelector.subjectClasses.every((cls) => subjectClasses.has(cls))
  if (!subjectMatches) return false
  if (contractSelector.ancestorClasses.length === 0) return true
  return contractSelector.ancestorClasses.every(
    (cls) => ancestorClasses.has(cls) || subjectClasses.has(cls),
  )
}

export function formatSpecificity(tuple: SpecificityTuple): string {
  return `${tuple[0]},${tuple[1]},${tuple[2]}`
}

export function computeMaxPartSpecificity(
  cssInputs: readonly CssSourceInput[],
  contract: ThemePartsContract,
): MaxSpecificityResult {
  const contractEntries: Array<{ part: ThemePartName; parsed: ParsedContractSelector }> = []
  for (const partName of THEME_PART_NAMES) {
    const def = contract.parts[partName]
    if (!def) continue
    for (const sel of def.selectors) {
      contractEntries.push({ part: partName, parsed: parseContractSelector(sel) })
    }
    for (const variant of Object.values(def.variants ?? {})) {
      for (const sel of variant.selectors) {
        contractEntries.push({ part: partName, parsed: parseContractSelector(sel) })
      }
    }
  }

  let maxSpec: SpecificityTuple = [0, 0, 0]
  let offenders: SpecificityMatch[] = []

  for (const input of cssInputs) {
    const root = postcss.parse(input.content, { from: input.file })
    root.walkRules((rule) => {
      if (rule.parent && rule.parent.type === 'atrule' && /keyframes$/i.test(rule.parent.name)) {
        return
      }
      const line = rule.source?.start?.line ?? 1
      selectorParser((parsedRoot) => {
        for (const sel of parsedRoot.nodes) {
          if (sel.type !== 'selector') continue
          for (const entry of contractEntries) {
            if (!ruleSelectorHitsContractSelector(sel, entry.parsed)) continue
            const spec = calculateSelectorSpecificity(sel)
            const cmp = compareSpecificity(spec, maxSpec)
            const match: SpecificityMatch = {
              file: input.file,
              line,
              selector: sel.toString().trim(),
              part: entry.part,
              contractSelector: entry.parsed.raw,
              specificity: spec,
            }
            if (cmp > 0) {
              maxSpec = spec
              offenders = [match]
            } else if (cmp === 0) {
              const dup = offenders.some(
                (o) =>
                  o.file === match.file &&
                  o.line === match.line &&
                  o.selector === match.selector &&
                  o.part === match.part,
              )
              if (!dup) offenders.push(match)
            }
          }
        }
      }).processSync(rule.selector)
    })
  }

  return {
    maxSpecificity: maxSpec,
    formatted: formatSpecificity(maxSpec),
    offenders,
  }
}
