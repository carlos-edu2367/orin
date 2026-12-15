import { cleanup, render } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { MarkdownMessage, markdownUrlTransform } from '../MarkdownMessage'

afterEach(() => {
  cleanup()
})

describe('MarkdownMessage markdownUrlTransform defense-in-depth (M1-R5)', () => {
  it('rejects HTTP(S) URLs containing userinfo credentials or control-char authority smuggling', () => {
    expect(markdownUrlTransform('https://user@evil.museum/path')).toBe('')
    expect(markdownUrlTransform('https://user:pass@evil.museum/path')).toBe('')
    expect(markdownUrlTransform('http://:secret@evil.museum/path')).toBe('')
    expect(markdownUrlTransform("https://sqlite.org'@evil.museum")).toBe('')
    expect(markdownUrlTransform('https://sqlite.org\x1c@93.184.216.34')).toBe('')
    expect(markdownUrlTransform('https://sqlite.org\x1f@evil.museum')).toBe('')
    expect(markdownUrlTransform('https://sqlite.org\x85@93.184.216.34')).toBe('')
  })

  it('preserves safe HTTP(S), workspace, relative, and mailto URLs', () => {
    expect(markdownUrlTransform('https://sqlite.org/fts5.html')).toBe('https://sqlite.org/fts5.html')
    expect(markdownUrlTransform('http://example.com/docs?a=1#top')).toBe(
      'http://example.com/docs?a=1#top',
    )
    expect(markdownUrlTransform('workspace://notes/plan.md')).toBe('workspace://notes/plan.md')
    expect(markdownUrlTransform('/relative/path')).toBe('/relative/path')
    expect(markdownUrlTransform('mailto:team@example.com')).toBe('mailto:team@example.com')
  })

  it('neutralizes smuggled userinfo autolinks when rendering MarkdownMessage', () => {
    const { container } = render(
      <MarkdownMessage
        content={
          'Veja https://sqlite.org\x1c@93.184.216.34 e https://sqlite.org)@93.184.216.34 e [SQLite](https://sqlite.org/fts5.html).'
        }
      />,
    )
    const anchors = Array.from(container.querySelectorAll('a'))
    const badHrefs = anchors
      .map((el) => el.getAttribute('href') ?? '')
      .filter((href) => href.includes('93.184.216.34'))
    expect(badHrefs).toEqual([])
    const safeAnchor = anchors.find((el) => el.textContent === 'SQLite')
    expect(safeAnchor).toBeDefined()
    expect(safeAnchor?.getAttribute('href')).toBe('https://sqlite.org/fts5.html')
  })
})
