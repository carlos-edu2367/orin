export function extractPartSelectors(partsJson: unknown): Array<{ part: string; selector: string }>
export function extractCoverageSelectors(partsJson: unknown): {
  parts: Array<{ part: string; selector: string }>
  neutral: Array<{ family: string; selector: string }>
  protected: Array<{ family: string; selector: string }>
}
export function summarizeCoverage(
  perScreen: Array<{
    screen: string
    label?: string
    totalButtons: number
    protectedButtons?: number
    partsCoveredButtons?: number
    neutralCoveredButtons?: number
    coveredButtons?: number
    uncovered: Array<{ id: string; classes: string[]; label: string; testId?: string | null }>
    byPart?: Record<string, number>
    byNeutral?: Record<string, number>
    byProtected?: Record<string, number>
  }>,
): {
  totalButtons: number
  protectedButtons: number
  eligibleButtons: number
  partsCoveredButtons: number
  neutralCoveredButtons: number
  coveredButtons: number
  uncoveredButtons: number
  coveragePercent: number
  partsPercent: number
  neutralPercent: number
  byPart: Record<string, number>
  byNeutral: Record<string, number>
  byProtected: Record<string, number>
  screens: Array<{
    screen: string
    label?: string
    totalButtons: number
    protectedButtons: number
    eligibleButtons: number
    partsCoveredButtons: number
    neutralCoveredButtons: number
    coveredButtons: number
    uncoveredButtons: number
    coveragePercent: number
    partsPercent: number
    neutralPercent: number
    uncovered: Array<{ id: string; classes: string[]; label: string; testId?: string | null }>
    byPart?: Record<string, number>
    byNeutral?: Record<string, number>
    byProtected?: Record<string, number>
  }>
}
export function formatCoverageReport(report: ReturnType<typeof summarizeCoverage>): string
export function runCoverage(options: {
  root: string
  partsPath: string
  screens?: string | string[]
  port?: number
  out?: string
  onProgress?: (msg: string) => void
}): Promise<ReturnType<typeof summarizeCoverage>>
