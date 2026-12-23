export function canonicalJson(value: unknown): string
export function sha256Short(text: string): string
export class StylePool {
  constructor(initialEntries?: Record<string, Record<string, string>>)
  intern(styleMap: Record<string, string>): string
  get(hash: string): Record<string, string> | undefined
  readonly size: number
  toJSON(): Record<string, Record<string, string>>
}
