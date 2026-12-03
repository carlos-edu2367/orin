import { describe, expect, it } from 'vitest'
import stylesheet from '../../../styles/agentos.css?raw'
import { plainTitle } from '../sessionStore'

describe('plainTitle', () => {
  it('drops markdown markers the first message leaves in an auto title', () => {
    expect(plainTitle('Vamos retomar o desenvolvimento do **app desktop KinoBy** a partir do **Marco M3'))
      .toBe('Vamos retomar o desenvolvimento do app desktop KinoBy a partir do Marco M3')
    expect(plainTitle('## Corrige o `pipeline.toml` e veja [o doc](https://x.dev)'))
      .toBe('Corrige o pipeline.toml e veja o doc')
    expect(plainTitle('__Urgente__ ajustar a*b no snake_case_name')).toBe('Urgente ajustar a*b no snake_case_name')
  })

  it('never returns an empty title', () => {
    expect(plainTitle('****')).toBe('****')
  })
})

describe('chat header title in the workspace shell', () => {
  it('keeps the portalled <h1> compact and single-line', () => {
    // ChatPage portals its title into .canvas-header__center, outside .chat__title,
    // where the global page <h1> (up to 76px, wrapping) would otherwise apply.
    expect(stylesheet).toMatch(/\.canvas-header__center h1[^{]*\{[^}]*font-size: 13\.5px;[^}]*white-space: nowrap;[^}]*text-overflow: ellipsis;/)
  })
})
