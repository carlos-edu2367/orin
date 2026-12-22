export interface StyleDiffItem {
  screen: string
  combination: string
  element: string
  pseudo: string | null
  property: string
  before: string | null
  after: string | null
}
export interface StructuralDiffItem {
  screen: string
  combination: string
  kind: string
  [key: string]: unknown
}
export interface DiffResult {
  hasUnallowedDiffs: boolean
  summary: {
    comparedScreens: number
    comparedCombinations: number
    comparedElements: number
    comparedPseudos: number
    screenDiffs: number
    combinationDiffs: number
    structuralDiffs: number
    styleDiffs: number
    allowedDiffs: number
  }
  screenDiffs: Array<Record<string, unknown>>
  combinationDiffs: Array<Record<string, unknown>>
  structuralDiffs: StructuralDiffItem[]
  styleDiffs: StyleDiffItem[]
  allowedDiffs: Array<StyleDiffItem & { reason: string }>
}
export function loadCapture(capturePath: string): unknown
export function loadExceptions(allowPath?: string | null): Array<Record<string, unknown>>
export function matchesException(rule: Record<string, unknown>, diffItem: StyleDiffItem): boolean
export function diffCaptures(baseCapture: unknown, currCapture: unknown, exceptions?: Array<Record<string, unknown>>): DiffResult
export function diffCapturePaths(basePath: string, currPath: string, exceptions?: Array<Record<string, unknown>>, only?: string[] | null): DiffResult
export function formatDiffReport(result: DiffResult, options?: { maxLines?: number }): string
