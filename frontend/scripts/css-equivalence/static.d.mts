export interface StaticDiffItem {
  file: string
  context: string
  atRule: string
  selector: string
  property: string
  kind: 'added' | 'removed' | 'value_changed'
  before: string | null
  after: string | null
}
export interface StaticResult {
  hasDiffs: boolean
  summary: {
    filesCompared: number
    contextsCompared: number
    declarationsCompared: number
    fileDiffs: number
    declarationDiffs: number
  }
  fileDiffs: Array<{ file: string; kind: string }>
  diffs: StaticDiffItem[]
}
export function resolveCssValue(value: string, tokenMap: Map<string, string>, stack?: Set<string>): string
export function compareStaticCssStrings(baseCss: string, currCss: string, label?: string): StaticResult
export function compareStaticCssPaths(basePath: string, currPath: string): StaticResult
export function formatStaticReport(result: StaticResult, options?: { maxLines?: number }): string
