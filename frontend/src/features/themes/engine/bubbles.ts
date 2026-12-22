/**
 * Ponto de extensão de balões (Onda 3E consumirá os atributos em `styles/bubbleShapes.css`).
 * Valida `shape.bubble` e emite `data-bubble-shape` e `data-bubble-tail`.
 */
import { assertSafeObject, ThemeCompileError } from './errors'
import type { ThemeBubbleShape, ThemeShape } from './types'

export const BUBBLE_SHAPES: ReadonlySet<ThemeBubbleShape> = new Set([
  'rounded',
  'square',
  'cut',
  'manga',
  'pixel',
])

const ALLOWED_BUBBLE_KEYS: ReadonlySet<string> = new Set(['shape', 'tail'])

export interface CompiledBubbles {
  readonly attributes: Record<string, string>
}

export function compileBubbles(bubble: ThemeShape['bubble']): CompiledBubbles {
  if (bubble === undefined) {
    return { attributes: {} }
  }
  const obj = assertSafeObject(bubble, 'shape.bubble')
  for (const key of Object.keys(obj)) {
    if (!ALLOWED_BUBBLE_KEYS.has(key)) {
      throw new ThemeCompileError('unknown_field', `Campo desconhecido "${key}"`, `shape.bubble.${key}`)
    }
  }
  const shape = obj.shape
  if (typeof shape !== 'string' || !BUBBLE_SHAPES.has(shape as ThemeBubbleShape)) {
    throw new ThemeCompileError(
      'invalid_bubble_shape',
      `Formato de balão inválido: "${String(shape)}"`,
      'shape.bubble.shape',
    )
  }
  const attributes: Record<string, string> = {
    'data-bubble-shape': shape,
  }
  if (obj.tail !== undefined) {
    if (typeof obj.tail !== 'boolean') {
      throw new ThemeCompileError('invalid_boolean', 'tail deve ser booleano', 'shape.bubble.tail')
    }
    attributes['data-bubble-tail'] = obj.tail ? 'true' : 'false'
  }
  return { attributes }
}
