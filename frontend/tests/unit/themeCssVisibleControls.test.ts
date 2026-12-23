import { describe, expect, it } from 'vitest'
import { revealHiddenChars } from '../../src/features/themes/css/visibleControls'

describe('revealHiddenChars', () => {
  it('shows bidi and zero-width characters instead of letting them reorder or hide the reviewed CSS', () => {
    const css = '/*\u202E*/ orin-app { color: #ff0000; } /*\u202C\u200B\u2066*/\n'
    expect(revealHiddenChars(css)).toBe(
      '/*\\u202E*/ orin-app { color: #ff0000; } /*\\u202C\\u200B\\u2066*/\n',
    )
  })

  it('keeps ordinary text, tabs, line breaks and accents as they are', () => {
    const css = 'orin-card {\r\n\tcolor: #fff; /* não muda, 漫画 */\n}'
    expect(revealHiddenChars(css)).toBe(css)
  })
})
