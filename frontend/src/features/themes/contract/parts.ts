export const THEME_PART_NAMES = [
  'app',
  'sidebar',
  'header',
  'composer',
  'button',
  'button-primary',
  'icon-button',
  'tab',
  'chip',
  'badge',
  'card',
  'field',
  'modal',
  'popover',
  'bubble-user',
  'bubble-assistant',
  'code-block',
  'tool-card',
] as const

export type ThemePartName = (typeof THEME_PART_NAMES)[number]

export const THEME_PART_PROPERTIES = [
  'background',
  'color',
  'radius',
  'border',
  'shadow',
  'frame',
] as const

export type ThemePartProperty = (typeof THEME_PART_PROPERTIES)[number]

export interface ThemePartVariant {
  readonly selectors: readonly string[]
}

export interface ThemePartDefinition {
  readonly selectors: readonly string[]
  readonly properties: readonly ThemePartProperty[]
  readonly extends?: ThemePartName
  readonly variants: Readonly<Record<string, ThemePartVariant>>
  readonly states: Readonly<Record<string, string>>
  readonly preserved: readonly string[]
}

export interface SurfaceSelectorFamily {
  readonly selectors: readonly string[]
  readonly reason: string
}

export type NeutralSurfaceFamily = SurfaceSelectorFamily
export type ProtectedSurfaceFamily = SurfaceSelectorFamily

export interface ThemePartsContract {
  readonly version: 1
  readonly parts: Readonly<Record<ThemePartName, ThemePartDefinition>>
  readonly neutral: Readonly<Record<string, NeutralSurfaceFamily>>
  readonly protected: Readonly<Record<string, ProtectedSurfaceFamily>>
}

import rawPartsContract from './parts.json'

export const THEME_PARTS_CONTRACT: ThemePartsContract =
  rawPartsContract as unknown as ThemePartsContract

const PART_NAME_SET: ReadonlySet<string> = new Set(THEME_PART_NAMES)

export function isThemePartName(value: string): value is ThemePartName {
  return PART_NAME_SET.has(value)
}

export function getThemePart(name: ThemePartName): ThemePartDefinition {
  return THEME_PARTS_CONTRACT.parts[name]
}

export function getAllThemeParts(): ReadonlyArray<readonly [ThemePartName, ThemePartDefinition]> {
  return THEME_PART_NAMES.map((name) => [name, THEME_PARTS_CONTRACT.parts[name]] as const)
}

export function getNeutralSurfaceFamilies(): Readonly<Record<string, NeutralSurfaceFamily>> {
  return THEME_PARTS_CONTRACT.neutral
}

export function getProtectedSurfaceFamilies(): Readonly<Record<string, ProtectedSurfaceFamily>> {
  return THEME_PARTS_CONTRACT.protected
}

export function partCssVar(part: ThemePartName, adjustment: string): string {
  return `--orin-part-${part}-${adjustment}`
}
