import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router-dom'
import { afterEach, describe, expect, it } from 'vitest'
import { MarkdownMessage, isInternalAppRoute } from '../MarkdownMessage'

afterEach(() => {
  cleanup()
})

describe('MarkdownMessage internal app links', () => {
  it('recognizes only app routes the Pulse links to', () => {
    expect(isInternalAppRoute('/chats/chat_abc123')).toBe(true)
    expect(isInternalAppRoute('/pulse/pulse_1')).toBe(true)
    expect(isInternalAppRoute('/chats/../settings')).toBe(false)
    expect(isInternalAppRoute('//evil.example/chats/x')).toBe(false)
    expect(isInternalAppRoute('https://example.com/chats/x')).toBe(false)
    expect(isInternalAppRoute('/settings')).toBe(false)
  })

  it('navigates inside the app instead of reloading it', () => {
    render(
      <MemoryRouter initialEntries={['/pulse']}>
        <Routes>
          <Route path="/pulse" element={<MarkdownMessage content="[Abrir conversa](/chats/chat_task_1)" />} />
          <Route path="/chats/:conversationId" element={<p>conversa aberta</p>} />
        </Routes>
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('link', { name: 'Abrir conversa' }))
    expect(screen.getByText('conversa aberta')).toBeInTheDocument()
  })

  it('still renders a plain link outside a router', () => {
    render(<MarkdownMessage content="[Abrir conversa](/chats/chat_task_1)" />)
    expect(screen.getByRole('link', { name: 'Abrir conversa' })).toHaveAttribute('href', '/chats/chat_task_1')
  })
})
