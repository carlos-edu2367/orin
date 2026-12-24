/**
 * Theme layout validation and cross-scope composition (Spec Section 7, Wave 3A).
 *
 * Ownership rule:
 * - `sidebar`, `header`, and `density` ALWAYS come from the `general` theme.
 * - `composer` comes from the current scope theme, falling back per-property to `general`.
 * - `codePanel` comes from the `code` theme, falling back to `general`.
 *
 * Therefore `compileLayout` only validates `theme.layout` for `compileTheme` (returning empty
 * attributes so a single-scope compile never leaks layout attributes), while `composeLayout`
 * produces the final `data-layout-*` attributes in the runtime from up to 3 themes.
 */
import { assertSafeObject, ThemeCompileError } from './errors'
import type { ThemeLayout } from './types'

const SIDEBAR_SIDES: ReadonlySet<string> = new Set(['left', 'right'])
const SIDEBAR_STYLES: ReadonlySet<string> = new Set(['docked', 'floating'])
const SIDEBAR_INITIALS: ReadonlySet<string> = new Set(['open', 'collapsed'])
const HEADER_MODES: ReadonlySet<string> = new Set(['normal', 'compact'])
const DENSITIES: ReadonlySet<string> = new Set(['compact', 'normal', 'comfortable'])
const COMPOSER_STYLES: ReadonlySet<string> = new Set(['docked', 'floating'])
const COMPOSER_WIDTHS: ReadonlySet<string> = new Set(['narrow', 'wide', 'full'])
const CODE_PANELS: ReadonlySet<string> = new Set(['right', 'left'])

const ALLOWED_LAYOUT_KEYS: ReadonlySet<string> = new Set([
  'sidebar',
  'header',
  'density',
  'composer',
  'codePanel',
])
const ALLOWED_SIDEBAR_KEYS: ReadonlySet<string> = new Set(['side', 'style', 'initial'])
const ALLOWED_COMPOSER_KEYS: ReadonlySet<string> = new Set(['style', 'width'])

export const LAYOUT_ATTR_NAMES = [
  'data-layout-sidebar-side',
  'data-layout-sidebar-style',
  'data-layout-header',
  'data-layout-density',
  'data-layout-composer',
  'data-layout-composer-width',
  'data-layout-code-panel',
] as const

export type LayoutAttrName = (typeof LAYOUT_ATTR_NAMES)[number]

export const LAYOUT_ATTR_ALLOWED_VALUES: Readonly<Record<LayoutAttrName, ReadonlySet<string>>> = {
  'data-layout-sidebar-side': new Set(['right']),
  'data-layout-sidebar-style': new Set(['floating']),
  'data-layout-header': new Set(['compact']),
  'data-layout-density': new Set(['compact', 'comfortable']),
  'data-layout-composer': new Set(['floating']),
  'data-layout-composer-width': new Set(['narrow', 'wide', 'full']),
  'data-layout-code-panel': new Set(['left']),
}

export interface CompiledLayout {
  readonly attributes: Record<string, string>
  readonly vars: Record<string, string>
}

export interface ComposedThemeLayout {
  readonly attributes: Readonly<Record<string, string>>
  readonly sidebarInitial: 'open' | 'collapsed' | null
  readonly composerWidth: 'narrow' | 'wide' | 'full' | null
}

export const EMPTY_COMPOSED_LAYOUT: ComposedThemeLayout = Object.freeze({
  attributes: Object.freeze({}),
  sidebarInitial: null,
  composerWidth: null,
})

export type ShellLockMode = 'builtin' | 'custom'

export interface ShellGeometry {
  readonly lock: ShellLockMode | null
  readonly css: string | null
}

export const EMPTY_SHELL_GEOMETRY: ShellGeometry = Object.freeze({
  lock: null,
  css: null,
})

const SHELL_LOCKED_PARTS = new Set([
  'sidebar',
  'header',
  'button',
  'button-primary',
  'icon-button',
  'chip',
  'badge',
  'tab',
  'field',
])

const FONT_FACE_BLOCK_RE = /@font-face\s*\{[^}]*\}/g
const CSS_VAR_DECL_RE = /^\s*(--orin-[a-z0-9-]+)\s*:\s*([^;]+);/gm
const PART_GEOM_VAR_RE = /^--orin-part-([a-z-]+)-(border-width|border-style|frame)$/

/**
 * Extracts the measure-affecting CSS declarations (font stacks, `@font-face` blocks, global border
 * width, and border-width/border-style/frame of shell parts) from a compiled `general` theme CSS
 * string and emits a scoped `html[data-shell-lock="custom"]` block so the sidebar and header keep
 * exact 0px-stable geometry when a mode overrides the active theme (Spec Section 8).
 */
export function extractShellGeometryCss(generalCompiledCss: string | null): string | null {
  if (!generalCompiledCss) return null

  const rootShellVars: string[] = []
  const containerShellVars: string[] = []
  // An animated frame has a still version for reduced motion (`compileStillImagesBlock`), which the shell keeps too.
  const stillShellVars: string[] = []
  const stillCss = generalCompiledCss.split('[data-reduce-motion="true"] {')[1]?.split('}')[0] ?? ''
  const seenRoot = new Set<string>()
  const seenContainer = new Set<string>()
  CSS_VAR_DECL_RE.lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = CSS_VAR_DECL_RE.exec(generalCompiledCss)) !== null) {
    const name = match[1]
    const value = match[2].trim()
    if (!value) continue

    if (name === '--orin-font-sans') {
      if (!seenContainer.has(name)) {
        seenContainer.add(name)
        containerShellVars.push(`  --orin-font-sans: ${value};`)
      }
      continue
    }
    if (name === '--orin-font-mono') {
      if (!seenContainer.has(name)) {
        seenContainer.add(name)
        containerShellVars.push(`  --orin-font-mono: ${value};`)
        containerShellVars.push(`  --mono: ${value};`)
      }
      continue
    }
    if (name === '--orin-border-w') {
      if (!seenRoot.has('--orin-shell-border-w')) {
        seenRoot.add('--orin-shell-border-w')
        rootShellVars.push(`  --orin-shell-border-w: ${value};`)
      }
      if (!seenContainer.has(name)) {
        seenContainer.add(name)
        containerShellVars.push(`  --orin-border-w: ${value};`)
      }
      continue
    }

    const partMatch = PART_GEOM_VAR_RE.exec(name)
    if (partMatch && SHELL_LOCKED_PARTS.has(partMatch[1])) {
      if (partMatch[2] === 'frame' && (partMatch[1] === 'badge' || partMatch[1] === 'field')) {
        continue
      }
      const target = `--orin-shell-part-${partMatch[1]}-${partMatch[2]}`
      if (!seenRoot.has(target)) {
        seenRoot.add(target)
        rootShellVars.push(`  ${target}: ${value};`)
        const still = stillCss.split(`${name}:`)[1]?.split(';')[0]
        if (still) stillShellVars.push(`${target}:${still};`)
      }
    }
  }

  const fontFaces = generalCompiledCss.match(FONT_FACE_BLOCK_RE) ?? []
  if (rootShellVars.length === 0 && containerShellVars.length === 0 && fontFaces.length === 0) {
    return null
  }

  const parts: string[] = []
  if (fontFaces.length > 0) {
    parts.push(fontFaces.join('\n\n'))
  }
  if (rootShellVars.length > 0) {
    parts.push(`html[data-shell-lock="custom"] {\n${rootShellVars.join('\n')}\n}`)
  }
  if (stillShellVars.length > 0) {
    const body = stillShellVars.join('')
    parts.push(
      `html[data-shell-lock="custom"][data-reduce-motion="true"] {${body}}
` +
        `@media (prefers-reduced-motion: reduce) { html[data-shell-lock="custom"] {${body}} }`,
    )
  }
  if (containerShellVars.length > 0) {
    parts.push(
      `html[data-shell-lock="custom"] .workspace-shell > .workspace-navigation,\n` +
        `html[data-shell-lock="custom"] .canvas-header,\n` +
        `html[data-shell-lock="custom"] .canvas-pinned-bar {\n${containerShellVars.join('\n')}\n}`,
    )
  }
  return `${parts.join('\n\n')}\n`
}

export interface ComposeLayoutSources {
  readonly general?: ThemeLayout
  readonly currentScope?: ThemeLayout
  readonly codeScope?: ThemeLayout
  readonly enabled?: boolean
}

function assertEnum(value: unknown, allowed: ReadonlySet<string>, path: string): void {
  if (typeof value !== 'string' || !allowed.has(value)) {
    throw new ThemeCompileError('invalid_enum', `Valor inválido "${String(value)}"`, path)
  }
}

/** Validates a ThemeLayout object strictly against schema v1. */
export function validateThemeLayout(layout?: ThemeLayout): ThemeLayout | undefined {
  if (layout === undefined) {
    return undefined
  }
  const obj = assertSafeObject(layout, 'layout')
  for (const key of Object.keys(obj)) {
    if (!ALLOWED_LAYOUT_KEYS.has(key)) {
      throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `layout.${key}`)
    }
  }
  if (obj.sidebar !== undefined) {
    const sb = assertSafeObject(obj.sidebar, 'layout.sidebar')
    for (const key of Object.keys(sb)) {
      if (!ALLOWED_SIDEBAR_KEYS.has(key)) {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `layout.sidebar.${key}`)
      }
    }
    if (sb.side !== undefined) assertEnum(sb.side, SIDEBAR_SIDES, 'layout.sidebar.side')
    if (sb.style !== undefined) assertEnum(sb.style, SIDEBAR_STYLES, 'layout.sidebar.style')
    if (sb.initial !== undefined) assertEnum(sb.initial, SIDEBAR_INITIALS, 'layout.sidebar.initial')
  }
  if (obj.header !== undefined) assertEnum(obj.header, HEADER_MODES, 'layout.header')
  if (obj.density !== undefined) assertEnum(obj.density, DENSITIES, 'layout.density')
  if (obj.composer !== undefined) {
    const comp = assertSafeObject(obj.composer, 'layout.composer')
    for (const key of Object.keys(comp)) {
      if (!ALLOWED_COMPOSER_KEYS.has(key)) {
        throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `layout.composer.${key}`)
      }
    }
    if (comp.style !== undefined) assertEnum(comp.style, COMPOSER_STYLES, 'layout.composer.style')
    if (comp.width !== undefined) assertEnum(comp.width, COMPOSER_WIDTHS, 'layout.composer.width')
  }
  if (obj.codePanel !== undefined) assertEnum(obj.codePanel, CODE_PANELS, 'layout.codePanel')

  return layout
}

/**
 * Validates `theme.layout` inside `compileTheme`.
 * Layout attributes are composed across scopes in the runtime via `composeLayout`, not emitted per-scope here.
 */
export function compileLayout(layout?: ThemeLayout): CompiledLayout {
  validateThemeLayout(layout)
  return { attributes: {}, vars: {} }
}

/**
 * Composes `data-layout-*` attributes, initial sidebar state, and composer width override
 * from the general, current-scope, and code-scope themes. Only non-default values are emitted.
 */
export function composeLayout(sources: ComposeLayoutSources): ComposedThemeLayout {
  if (sources.enabled === false) {
    return EMPTY_COMPOSED_LAYOUT
  }

  const general = validateThemeLayout(sources.general)
  const current = validateThemeLayout(sources.currentScope)
  const code = validateThemeLayout(sources.codeScope)

  const attributes: Record<string, string> = {}

  // Sidebar, header, and density come strictly from the general theme
  if (general?.sidebar?.side === 'right') {
    attributes['data-layout-sidebar-side'] = 'right'
  }
  if (general?.sidebar?.style === 'floating') {
    attributes['data-layout-sidebar-style'] = 'floating'
  }
  const sidebarInitial = general?.sidebar?.initial ?? null

  if (general?.header === 'compact') {
    attributes['data-layout-header'] = 'compact'
  }
  if (general?.density === 'compact' || general?.density === 'comfortable') {
    attributes['data-layout-density'] = general.density
  }

  // Composer comes from the current scope theme, falling back per-property to general
  const composerStyle = current?.composer?.style ?? general?.composer?.style
  if (composerStyle === 'floating') {
    attributes['data-layout-composer'] = 'floating'
  }
  const composerWidth = current?.composer?.width ?? general?.composer?.width ?? null
  if (composerWidth !== null) {
    attributes['data-layout-composer-width'] = composerWidth
  }

  // Code panel side comes from the code scope theme, falling back to general
  const codePanel = code?.codePanel ?? general?.codePanel
  if (codePanel === 'left') {
    attributes['data-layout-code-panel'] = 'left'
  }

  return {
    attributes,
    sidebarInitial,
    composerWidth,
  }
}
