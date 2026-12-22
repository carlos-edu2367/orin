export interface MatrixCombination {
  id: string
  themePreference: string
  resolvedTheme: string
  accent: string
  glass: 'subtle' | 'standard' | 'vivid'
  ambient: 'on' | 'off'
  width: number
  height: number
  colorScheme: 'dark' | 'light' | null
  interactiveState: 'hover' | 'focus-visible' | 'hover-tree' | 'active-tree' | 'focus-within-tree' | null
  desktop?: boolean
  contrast?: 'standard' | 'enhanced'
  messageStyle?: 'bubble' | 'bar'
  motion?: boolean
}
export const BUILTIN_THEMES: string[]
export const BUILTIN_ACCENTS: string[]
export const GLASS_INTENSITIES: string[]
export function getReactBucket(combo: MatrixCombination): string
export function orderByReactBucket(combos: MatrixCombination[]): MatrixCombination[]
export function getMatrixCombinations(options?: { quick?: boolean; set?: 'default' | 'extra' }): MatrixCombination[]
