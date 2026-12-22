import {
  createElement,
  useMemo,
  type ComponentPropsWithoutRef,
  type ElementType,
  type ReactNode,
  type Ref,
} from 'react'
import { useI18n, type UiLocale } from '../i18n'
import {
  getCustomThemeState,
  useCustomThemeState,
  type CustomThemeState,
} from '../features/themes/customThemeStore'
import { OrinMascot } from './OrinMascot'

export type ProtectedSurfacePositionMode = 'relative' | 'preserve'
export type ProtectedSurfaceZIndexMode = 'raise' | 'preserve'
export type ProtectedSurfaceBackdropMode = 'opaque' | 'transparent'

export interface ProtectedSurfaceOptions {
  /**
   * Controls whether protectedSurface.css applies `position: relative` when a custom theme is active.
   * Use `'preserve'` when the root element already sets `fixed`, `absolute`, or `sticky`.
   * @default 'relative'
   */
  readonly position?: ProtectedSurfacePositionMode
  /**
   * Controls whether protectedSurface.css applies `z-index: 1` when a custom theme is active.
   * Use `'preserve'` when the root element already sets a non-auto `z-index`.
   * @default 'raise'
   */
  readonly zIndex?: ProtectedSurfaceZIndexMode
  /**
   * Controls whether protectedSurface.css enforces an opaque app surface background when a custom theme is active.
   * Use `'transparent'` only for wrappers whose inner card already renders the rounded opaque surface. Compact
   * controls such as the permission pill stay opaque, so the themed composer never shows behind their label.
   * @default 'opaque'
   */
  readonly backdrop?: ProtectedSurfaceBackdropMode
}

export interface ProtectedSurfaceAttributes {
  readonly 'data-orin-protected': string
  readonly 'data-theme'?: 'dark' | 'light'
  readonly 'data-accent'?: string
  readonly 'data-glass'?: string
}

const INACTIVE_ATTRS: ProtectedSurfaceAttributes = Object.freeze({
  'data-orin-protected': '',
})

function buildProtectedTokens(options?: ProtectedSurfaceOptions): string {
  if (!options) return ''
  const tokens: string[] = []
  if (options.position === 'preserve') tokens.push('preserve-position')
  if (options.zIndex === 'preserve') tokens.push('preserve-z')
  if (options.backdrop === 'transparent') tokens.push('transparent')
  return tokens.join(' ')
}

export function getProtectedSurfaceAttributes(
  state: CustomThemeState = getCustomThemeState(),
  options?: ProtectedSurfaceOptions,
): ProtectedSurfaceAttributes {
  if (!state.active) {
    return INACTIVE_ATTRS
  }
  return {
    'data-orin-protected': buildProtectedTokens(options),
    'data-theme': state.variant,
    'data-accent': state.accent,
    'data-glass': state.glass,
  }
}

/**
 * Merges protected-surface attributes onto an existing props object without emitting duplicate attributes.
 * When a custom theme is inactive, existing `data-theme`/`data-accent`/`data-glass` attributes (if any)
 * are preserved untouched and only `data-orin-protected=""` is added.
 * When a custom theme is active, the protected attributes take precedence so the surface always resets
 * to the app's real variant, accent, and glass tokens.
 */
export function mergeProtectedSurfaceProps<T extends Record<string, unknown>>(
  props: T,
  protectedAttrs: ProtectedSurfaceAttributes,
): T & ProtectedSurfaceAttributes {
  const merged: Record<string, unknown> = { ...props }
  merged['data-orin-protected'] = protectedAttrs['data-orin-protected']
  if (protectedAttrs['data-theme'] !== undefined) {
    merged['data-theme'] = protectedAttrs['data-theme']
  }
  if (protectedAttrs['data-accent'] !== undefined) {
    merged['data-accent'] = protectedAttrs['data-accent']
  }
  if (protectedAttrs['data-glass'] !== undefined) {
    merged['data-glass'] = protectedAttrs['data-glass']
  }
  return merged as T & ProtectedSurfaceAttributes
}

export function useProtectedSurface(
  options?: ProtectedSurfaceOptions,
): ProtectedSurfaceAttributes {
  const state = useCustomThemeState()
  const position = options?.position
  const zIndex = options?.zIndex
  const backdrop = options?.backdrop
  return useMemo(
    () => getProtectedSurfaceAttributes(state, { position, zIndex, backdrop }),
    [state, position, zIndex, backdrop],
  )
}

export type ProtectedSurfaceProps<T extends ElementType = 'div'> = {
  as?: T
  positionMode?: ProtectedSurfacePositionMode
  zIndexMode?: ProtectedSurfaceZIndexMode
  backdropMode?: ProtectedSurfaceBackdropMode
  elementRef?: Ref<HTMLElement>
  children?: ReactNode
} & Omit<
  ComponentPropsWithoutRef<T>,
  'as' | 'positionMode' | 'zIndexMode' | 'backdropMode' | 'elementRef' | 'children'
>

export function ProtectedSurface<T extends ElementType = 'div'>({
  as,
  positionMode,
  zIndexMode,
  backdropMode,
  elementRef,
  children,
  ...rest
}: ProtectedSurfaceProps<T>) {
  const protectedAttrs = useProtectedSurface({
    position: positionMode,
    zIndex: zIndexMode,
    backdrop: backdropMode,
  })
  const Component = (as ?? 'div') as ElementType
  const merged = mergeProtectedSurfaceProps(
    rest as Record<string, unknown>,
    protectedAttrs,
  )
  return createElement(
    Component,
    elementRef ? { ...merged, ref: elementRef } : merged,
    children,
  )
}

const SEAL_COPY: Readonly<Record<UiLocale, { readonly label: string; readonly ariaLabel: string }>> = {
  'pt-BR': {
    label: 'Orin',
    ariaLabel: 'Superfície protegida oficial do Orin',
  },
  en: {
    label: 'Orin',
    ariaLabel: 'Official protected Orin surface',
  },
}

export interface OrinProtectedSealProps {
  readonly className?: string
}

/**
 * Fixed Orin verification badge shown on real permission and approval cards only while a custom theme
 * is active, preventing background art from impersonating real approval prompts.
 * Renders nothing when no custom theme is active.
 */
export function OrinProtectedSeal({ className }: OrinProtectedSealProps) {
  const state = useCustomThemeState()
  const { locale } = useI18n()
  if (!state.active) {
    return null
  }
  const copy = SEAL_COPY[locale] ?? SEAL_COPY['pt-BR']
  const classes = className ? `orin-protected-seal ${className}` : 'orin-protected-seal'
  return (
    <span
      className={classes}
      data-testid="orin-protected-seal"
      role="note"
      aria-label={copy.ariaLabel}
    >
      <OrinMascot size={14} variant="mini" ariaHidden />
      <span className="orin-protected-seal__label">{copy.label}</span>
    </span>
  )
}
