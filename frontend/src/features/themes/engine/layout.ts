/**
 * Ponto de extensão de layout (Onda 3A adicionará a emissão de `data-layout-*`).
 * Nesta onda, valida rigorosamente `theme.layout` contra o schema v1 para impedir
 * entradas inválidas ou hostis e expõe o contrato estável para o compilador.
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

export interface CompiledLayout {
  readonly attributes: Record<string, string>
  readonly vars: Record<string, string>
}

function assertEnum(value: unknown, allowed: ReadonlySet<string>, path: string): void {
  if (typeof value !== 'string' || !allowed.has(value)) {
    throw new ThemeCompileError('invalid_enum', `Valor inválido "${String(value)}"`, path)
  }
}

export function compileLayout(layout?: ThemeLayout): CompiledLayout {
  if (layout === undefined) {
    return { attributes: {}, vars: {} }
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

  // Emissão de data-layout-* fica a cargo do pacote 3A na onda 3.
  return { attributes: {}, vars: {} }
}
