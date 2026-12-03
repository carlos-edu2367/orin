import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { AnsiTerminalView } from '../AnsiTerminalView'

describe('AnsiTerminalView (R-68)', () => {
  it('renders incremental ANSI output chunks safely with fallback in headless JSDOM', () => {
    const chunk1 = '\x1b[32mPASS\x1b[0m tests/unit/a.test.ts\n'
    const chunk2 = '\x1b[31mFAIL\x1b[0m tests/unit/b.test.ts\n'

    const { rerender } = render(
      <AnsiTerminalView chunks={[chunk1]} testId="term-test" />,
    )

    const fallback = screen.getByTestId('term-test-fallback')
    expect(fallback).toHaveTextContent('PASS tests/unit/a.test.ts')
    expect(fallback.textContent).not.toContain('\x1b[32m')

    rerender(
      <AnsiTerminalView chunks={[chunk1, chunk2]} testId="term-test" />,
    )
    expect(screen.getByTestId('term-test-fallback')).toHaveTextContent('FAIL tests/unit/b.test.ts')
  })
})
