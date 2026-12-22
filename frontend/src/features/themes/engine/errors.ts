/** Erro lançado quando a entrada de compilação de tema viola o contrato ou a serialização tipada. */
export class ThemeCompileError extends Error {
  readonly code: string
  readonly path?: string

  constructor(code: string, message: string, path?: string) {
    super(path ? `${path}: ${message}` : message)
    this.name = 'ThemeCompileError'
    this.code = code
    this.path = path
  }
}

export const FORBIDDEN_KEYS: ReadonlySet<string> = new Set([
  '__proto__',
  'constructor',
  'prototype',
])

export function assertSafeObject(
  value: unknown,
  path: string,
): Record<string, unknown> {
  if (typeof value !== 'object' || value === null || Array.isArray(value)) {
    throw new ThemeCompileError('invalid_object', 'Valor deve ser um objeto', path)
  }
  const obj = value as Record<string, unknown>
  for (const key of Object.keys(obj)) {
    if (FORBIDDEN_KEYS.has(key)) {
      throw new ThemeCompileError('forbidden_key', `Chave proibida "${key}"`, path)
    }
  }
  return obj
}

export function assertNoForbiddenKeys(value: unknown, path: string): void {
  if (typeof value !== 'object' || value === null) return
  const obj = value as Record<string, unknown>
  for (const key of Object.keys(obj)) {
    if (FORBIDDEN_KEYS.has(key)) {
      throw new ThemeCompileError('forbidden_key', `Chave proibida "${key}"`, path)
    }
  }
}

export function clampFiniteNumber(
  value: unknown,
  min: number,
  max: number,
  path: string,
  integer = false,
): number {
  if (typeof value !== 'number' || !Number.isFinite(value)) {
    throw new ThemeCompileError('invalid_number', 'Número finito obrigatório', path)
  }
  const clamped = Math.min(max, Math.max(min, value))
  return integer ? Math.round(clamped) : clamped
}

export function formatNumber(value: number, decimals = 4): string {
  if (!Number.isFinite(value)) {
    throw new ThemeCompileError('invalid_number', 'Número não finito ao serializar')
  }
  const rounded = Number(value.toFixed(decimals))
  return Object.is(rounded, -0) ? '0' : String(rounded)
}
