import fs from 'node:fs'
import path from 'node:path'
import ts from 'typescript'
import {
  APPROVAL_API_FUNCTIONS,
  APPROVAL_OPTION_NAMES,
  SECRET_ISSUING_API_FUNCTIONS,
  type ProtectedSurfaceEntry,
  type ProtectedSurfaceException,
} from '../../../src/features/themes/protectedSurfaces'

export type SensitiveFindingKind = 'password-input' | 'approval-api-call' | 'approval-option'

export interface SensitiveFinding {
  readonly file: string
  readonly line: number
  readonly kind: SensitiveFindingKind
  readonly detail: string
}

export interface FileProtectionAnalysis {
  readonly file: string
  readonly findings: readonly SensitiveFinding[]
  readonly usesProtection: boolean
  /** JSX elements that receive the protection: `<ProtectedSurface>`, `{...hookResult}` or a merged props object. */
  readonly protectedElements: number
  /** Results of `useProtectedSurface()` that never reach a JSX element. */
  readonly unusedProtections: readonly string[]
}

export interface ProtectionGuardReport {
  readonly unregisteredSensitiveFiles: readonly FileProtectionAnalysis[]
  readonly unprotectedCatalogFiles: readonly string[]
  readonly missingCatalogFiles: readonly string[]
  readonly staleExceptions: readonly string[]
  readonly elementCountMismatches: readonly string[]
  readonly unusedProtections: readonly string[]
}

const APPROVAL_FN_SET: ReadonlySet<string> = new Set([...APPROVAL_API_FUNCTIONS, ...SECRET_ISSUING_API_FUNCTIONS])
const APPROVAL_OPTION_SET: ReadonlySet<string> = new Set(APPROVAL_OPTION_NAMES)
const DIRECT_APPROVE_PATH_RE = /\/approve(?:$|[?#/])/i

function getLine(sf: ts.SourceFile, node: ts.Node): number {
  return sf.getLineAndCharacterOfPosition(node.getStart(sf)).line + 1
}

function expressionContainsPasswordLiteral(expr: ts.Expression): boolean {
  if (ts.isStringLiteral(expr) || ts.isNoSubstitutionTemplateLiteral(expr)) {
    return expr.text === 'password'
  }
  if (ts.isParenthesizedExpression(expr)) {
    return expressionContainsPasswordLiteral(expr.expression)
  }
  if (ts.isConditionalExpression(expr)) {
    return (
      expressionContainsPasswordLiteral(expr.whenTrue) ||
      expressionContainsPasswordLiteral(expr.whenFalse)
    )
  }
  if (ts.isBinaryExpression(expr)) {
    return (
      expressionContainsPasswordLiteral(expr.left) ||
      expressionContainsPasswordLiteral(expr.right)
    )
  }
  if (ts.isAsExpression(expr) || ts.isSatisfiesExpression(expr)) {
    return expressionContainsPasswordLiteral(expr.expression)
  }
  return false
}

function collectApprovalCalleeNames(expr: ts.Expression, out: Set<string>): void {
  if (ts.isIdentifier(expr)) {
    if (APPROVAL_FN_SET.has(expr.text)) {
      out.add(expr.text)
    }
    return
  }
  if (ts.isPropertyAccessExpression(expr)) {
    if (APPROVAL_FN_SET.has(expr.name.text)) {
      out.add(expr.name.text)
    }
    return
  }
  if (ts.isParenthesizedExpression(expr)) {
    collectApprovalCalleeNames(expr.expression, out)
    return
  }
  if (ts.isConditionalExpression(expr)) {
    collectApprovalCalleeNames(expr.whenTrue, out)
    collectApprovalCalleeNames(expr.whenFalse, out)
  }
}

function stringLiteralOrTemplateText(expr: ts.Expression): string | null {
  if (ts.isStringLiteral(expr) || ts.isNoSubstitutionTemplateLiteral(expr)) {
    return expr.text
  }
  if (ts.isTemplateExpression(expr)) {
    return [expr.head.text, ...expr.templateSpans.map((span) => span.literal.text)].join('${...}')
  }
  return null
}

function callRequestsApproveEndpoint(node: ts.CallExpression): string | null {
  if (
    ts.isPropertyAccessExpression(node.expression) &&
    node.expression.name.text === 'request' &&
    node.arguments.length > 0 &&
    ts.isObjectLiteralExpression(node.arguments[0])
  ) {
    for (const prop of node.arguments[0].properties) {
      if (
        ts.isPropertyAssignment(prop) &&
        ts.isIdentifier(prop.name) &&
        prop.name.text === 'path'
      ) {
        const text = stringLiteralOrTemplateText(prop.initializer)
        if (text && DIRECT_APPROVE_PATH_RE.test(text)) {
          return text
        }
      }
    }
  }
  return null
}

/** Whether an expression carries `name`: the identifier itself, a merge call, a memo or an object spread of it. */
function expressionCarries(expr: ts.Node, name: string): boolean {
  if (ts.isIdentifier(expr)) return expr.text === name
  if (ts.isCallExpression(expr)) return expr.arguments.some((arg) => expressionCarries(arg, name))
  if (ts.isObjectLiteralExpression(expr)) {
    return expr.properties.some((prop) => ts.isSpreadAssignment(prop) && expressionCarries(prop.expression, name))
  }
  if (ts.isParenthesizedExpression(expr) || ts.isAsExpression(expr)) return expressionCarries(expr.expression, name)
  if (ts.isConditionalExpression(expr)) {
    return expressionCarries(expr.whenTrue, name) || expressionCarries(expr.whenFalse, name)
  }
  return false
}

function countProtectedElements(scope: ts.Node, hookName: string): number {
  let count = 0
  const visit = (node: ts.Node) => {
    if (
      ts.isJsxOpeningLikeElement(node) &&
      node.attributes.properties.some((prop) => ts.isJsxSpreadAttribute(prop) && expressionCarries(prop.expression, hookName))
    ) {
      count += 1
    }
    ts.forEachChild(node, visit)
  }
  visit(scope)
  return count
}

/**
 * Parses a TypeScript/TSX source string via the TypeScript compiler AST and detects:
 * 1. Any `<input>` with `type="password"` (literal or conditional expression).
 * 2. Any call to a monitored approval API function or direct `/approve` request.
 * 3. Whether the file imports and uses `useProtectedSurface` or `<ProtectedSurface>`.
 */
export function analyzeSourceForProtection(
  file: string,
  source: string,
): FileProtectionAnalysis {
  const normalized = file.replace(/\\/g, '/')
  const scriptKind = normalized.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS
  const sf = ts.createSourceFile(normalized, source, ts.ScriptTarget.Latest, true, scriptKind)

  const findings: SensitiveFinding[] = []
  let importsProtectedHelper = false
  let invokesProtectedHelper = false
  let protectedTagCount = 0
  const hookResults: Array<{ readonly name: string; readonly scope: ts.Node }> = []

  const visit = (node: ts.Node) => {
    // Track imports from ProtectedSurface
    if (ts.isImportDeclaration(node) && ts.isStringLiteral(node.moduleSpecifier)) {
      if (node.moduleSpecifier.text.endsWith('ProtectedSurface')) {
        const bindings = node.importClause?.namedBindings
        if (bindings && ts.isNamedImports(bindings)) {
          for (const spec of bindings.elements) {
            const importedName = (spec.propertyName ?? spec.name).text
            if (importedName === 'useProtectedSurface' || importedName === 'ProtectedSurface') {
              importsProtectedHelper = true
            }
          }
        }
      }
    }

    // Track JSX usage: <ProtectedSurface ...> and <input type="password" ...>
    if (ts.isJsxOpeningLikeElement(node)) {
      const tagName = node.tagName.getText(sf)
      if (tagName === 'ProtectedSurface') {
        invokesProtectedHelper = true
        protectedTagCount += 1
      }
      if (tagName === 'input') {
        for (const prop of node.attributes.properties) {
          if (ts.isJsxAttribute(prop) && prop.name.getText(sf) === 'type' && prop.initializer) {
            if (ts.isStringLiteral(prop.initializer) && prop.initializer.text === 'password') {
              findings.push({
                file: normalized,
                line: getLine(sf, prop),
                kind: 'password-input',
                detail: '<input type="password">',
              })
            } else if (
              ts.isJsxExpression(prop.initializer) &&
              prop.initializer.expression &&
              expressionContainsPasswordLiteral(prop.initializer.expression)
            ) {
              findings.push({
                file: normalized,
                line: getLine(sf, prop),
                kind: 'password-input',
                detail: `<input type={${prop.initializer.expression.getText(sf)}}>`,
              })
            }
          }
        }
      }
    }

    // Track `const x = useProtectedSurface(...)`, scoped to the function that owns it
    if (
      ts.isVariableDeclaration(node) &&
      ts.isIdentifier(node.name) &&
      node.initializer &&
      ts.isCallExpression(node.initializer) &&
      ts.isIdentifier(node.initializer.expression) &&
      node.initializer.expression.text === 'useProtectedSurface'
    ) {
      let scope: ts.Node = node
      while (scope.parent && !ts.isFunctionLike(scope)) scope = scope.parent
      hookResults.push({ name: node.name.text, scope })
    }

    // Track options that lift a safeguard: `{ trust_workspace: true }`
    if (
      ts.isPropertyAssignment(node) &&
      (ts.isIdentifier(node.name) || ts.isStringLiteral(node.name)) &&
      APPROVAL_OPTION_SET.has(node.name.text) &&
      node.initializer.kind !== ts.SyntaxKind.FalseKeyword
    ) {
      findings.push({
        file: normalized,
        line: getLine(sf, node),
        kind: 'approval-option',
        detail: node.name.text,
      })
    }

    // Track call expressions: useProtectedSurface(...) and approval API calls
    if (ts.isCallExpression(node)) {
      if (ts.isIdentifier(node.expression) && node.expression.text === 'useProtectedSurface') {
        invokesProtectedHelper = true
      }
      const matchedApprovals = new Set<string>()
      collectApprovalCalleeNames(node.expression, matchedApprovals)
      for (const fnName of matchedApprovals) {
        findings.push({
          file: normalized,
          line: getLine(sf, node),
          kind: 'approval-api-call',
          detail: `${fnName}(...)`,
        })
      }
      const approveEndpoint = callRequestsApproveEndpoint(node)
      if (approveEndpoint) {
        findings.push({
          file: normalized,
          line: getLine(sf, node),
          kind: 'approval-api-call',
          detail: `request({ path: ${approveEndpoint} })`,
        })
      }
    }

    ts.forEachChild(node, visit)
  }

  visit(sf)

  let protectedElements = protectedTagCount
  const unusedProtections: string[] = []
  for (const { name, scope } of hookResults) {
    const elements = countProtectedElements(scope, name)
    protectedElements += elements
    if (elements === 0) unusedProtections.push(`${name}@L${getLine(sf, scope)}`)
  }

  return {
    file: normalized,
    findings,
    usesProtection: importsProtectedHelper && invokesProtectedHelper,
    protectedElements,
    unusedProtections,
  }
}

export function walkFrontendProductionCode(
  srcRoot: string,
  frontendRoot: string,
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
      walkFrontendProductionCode(full, frontendRoot, out)
      continue
    }
    if (/\.test\.[jt]sx?$/i.test(entry.name) || /\.spec\.[jt]sx?$/i.test(entry.name)) {
      continue
    }
    if (entry.name.endsWith('.ts') || entry.name.endsWith('.tsx')) {
      const rel = path.relative(frontendRoot, full).replace(/\\/g, '/')
      // Exclude API definition modules themselves; monitor only callers/UI files.
      if (rel.startsWith('src/api/')) continue
      out.push(rel)
    }
  }
  return out.sort()
}

export function evaluateProtectionGuard(
  sources: ReadonlyArray<{ readonly file: string; readonly content: string }>,
  entries: readonly ProtectedSurfaceEntry[],
  exceptions: readonly ProtectedSurfaceException[],
): ProtectionGuardReport {
  const analyses = new Map<string, FileProtectionAnalysis>()
  for (const item of sources) {
    const normalized = item.file.replace(/\\/g, '/')
    analyses.set(normalized, analyzeSourceForProtection(normalized, item.content))
  }

  const catalogFiles = new Set<string>()
  for (const entry of entries) {
    if (entry.implemented && entry.file) {
      catalogFiles.add(entry.file.replace(/\\/g, '/'))
    }
  }
  const exceptionFiles = new Set<string>(exceptions.map((e) => e.file.replace(/\\/g, '/')))

  const unregisteredSensitiveFiles: FileProtectionAnalysis[] = []
  for (const analysis of analyses.values()) {
    if (analysis.findings.length === 0) continue
    if (!catalogFiles.has(analysis.file) && !exceptionFiles.has(analysis.file)) {
      unregisteredSensitiveFiles.push(analysis)
    }
  }

  const missingCatalogFiles: string[] = []
  const unprotectedCatalogFiles: string[] = []
  for (const file of catalogFiles) {
    const analysis = analyses.get(file)
    if (!analysis) {
      missingCatalogFiles.push(file)
    } else if (!analysis.usesProtection) {
      unprotectedCatalogFiles.push(file)
    }
  }

  const staleExceptions: string[] = []
  for (const exc of exceptions) {
    const file = exc.file.replace(/\\/g, '/')
    const analysis = analyses.get(file)
    if (!analysis) {
      missingCatalogFiles.push(file)
    } else if (analysis.findings.length === 0) {
      staleExceptions.push(file)
    }
  }

  const expectedElements = new Map<string, number>()
  for (const entry of entries) {
    if (!entry.implemented || !entry.file) continue
    const file = entry.file.replace(/\\/g, '/')
    expectedElements.set(file, (expectedElements.get(file) ?? 0) + (entry.elements ?? 1))
  }
  const elementCountMismatches: string[] = []
  for (const [file, expected] of expectedElements) {
    const actual = analyses.get(file)?.protectedElements
    if (actual !== undefined && actual !== expected) elementCountMismatches.push(`${file}: ${actual} (catalog: ${expected})`)
  }

  return {
    unregisteredSensitiveFiles,
    unprotectedCatalogFiles,
    missingCatalogFiles,
    staleExceptions,
    elementCountMismatches,
    // The helper itself merges the attributes into createElement, so it has no JSX element to count.
    unusedProtections: [...analyses.values()].filter((a) => a.file !== 'src/components/ProtectedSurface.tsx').flatMap((a) => a.unusedProtections.map((item) => `${a.file}: ${item}`)),
  }
}
