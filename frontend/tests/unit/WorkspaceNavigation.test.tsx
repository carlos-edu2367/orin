import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ApiClient } from '../../src/api/client'
import { WorkspaceNavigation } from '../../src/features/projects/WorkspaceNavigation'
import { I18nProvider, useI18n } from '../../src/i18n'

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } })
}

function LocationProbe() {
  return <output data-testid="location">{useLocation().pathname}</output>
}

function LocaleSwitchProbe() {
  const { locale, setLocale } = useI18n()
  return (
    <button
      type="button"
      data-testid="toggle-test-locale"
      onClick={() => setLocale(locale === 'en' ? 'pt-BR' : 'en', { persist: false })}
    >
      {locale}
    </button>
  )
}

describe('WorkspaceNavigation', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('keeps project creation available and opens project chats in the normal composer route', async () => {
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      if (url.includes('/v1/projects/sidebar')) {
        return json({ items: [{ project_id: 'project-a', name: 'AgentOS', description: null, chats: [{ conversation_id: 'chat-a', title: 'Primeiro chat', state: 'completed', updated_at: null }] }] })
      }
      return json({ items: [] })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/chats/chat-a']}>
          <Routes>
            <Route path="/chats/:id" element={<><WorkspaceNavigation client={client} /><LocationProbe /></>} />
            <Route path="*" element={<LocationProbe />} />
          </Routes>
        </MemoryRouter>
      </I18nProvider>,
    )

    fireEvent.click(screen.getByRole('tab', { name: 'Projects' }))
    await screen.findByText('AgentOS')
    expect(await screen.findByRole('button', { name: 'Create project' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'New chat — AgentOS' }))

    expect(screen.queryByRole('dialog', { name: 'Create project' })).not.toBeInTheDocument()
    expect(screen.getByTestId('location')).toHaveTextContent('/projects/project-a/new')
  })

  it('switches visible labels and relative timestamps cleanly between en and pt-BR', async () => {
    const twoHoursAgo = new Date(Date.now() - 2 * 60 * 60 * 1000).toISOString()
    const fetchImpl = vi.fn<typeof fetch>(async (input) => {
      const url = typeof input === 'string' ? input : (input as Request).url ?? String(input)
      if (url.includes('/v1/conversations')) {
        return json({
          items: [
            { conversation_id: 'chat-1', title: 'Roadmap sync', state: 'completed', updated_at: twoHoursAgo },
          ],
        })
      }
      return json({ items: [] })
    })
    const client = new ApiClient({ fetchImpl, maxAttempts: 1 })

    render(
      <I18nProvider initialLocale="en">
        <MemoryRouter initialEntries={['/']}>
          <LocaleSwitchProbe />
          <WorkspaceNavigation client={client} />
        </MemoryRouter>
      </I18nProvider>,
    )

    expect(await screen.findByTestId('conversation-time-chat-1')).toHaveTextContent('2h ago')
    expect(screen.getByText('Recent conversations')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Library' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Connections' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Settings' })).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('toggle-test-locale'))

    expect(screen.getByTestId('conversation-time-chat-1')).toHaveTextContent('há 2h')
    expect(screen.getByText('Conversas recentes')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Biblioteca' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Conexões' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Configurações' })).toBeInTheDocument()
  })
})
