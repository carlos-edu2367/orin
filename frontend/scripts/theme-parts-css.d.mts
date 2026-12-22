export const CONTRACT_PATH: string
export const OUTPUT_PATH: string
export const BORDERLESS_SELECTORS: readonly string[]
export const INNER_SELECTORS: readonly string[]
export const PART_STATES: Readonly<Record<string, readonly ('hover' | 'active' | 'focus' | 'disabled')[]>>
export const FOCUS_SUFFIXES: readonly string[]
export function buildThemePartsCss(contract: unknown): string
