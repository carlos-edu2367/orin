export const TOOL_STYLE_IDS: Set<string>
export const IGNORED_TAGS: Set<string>
export const PSEUDO_ELEMENTS: string[]
export function buildElementSegment(tagName: string, classList: Iterable<string>, siblingIndex: number): string
export function shouldIgnoreElement(tagName: string, elementId?: string): boolean
export function shouldIncludeProperty(propertyName: string): boolean
