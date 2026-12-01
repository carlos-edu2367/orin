import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation, useNavigate } from 'react-router-dom'
import { ApiError } from '../../api/errors'
import { buildConversationDeepLinkPath, DesktopDeepLinkListener } from '../../app/App'
import { AppErrorBoundary, buildDiagnosticText, RouteErrorBoundary } from '../AppErrorBoundary'

function ThrowingChild({ error }: { error: unknown }): never {
  throw error
}

describe('AppErrorBoundary e RouteErrorBoundary (R-14)', () => {
  let consoleErrorSpy: ReturnType<typeof vi.spyOn>

  beforeEach(() => {
    consoleErrorSpy = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  afterEach(() => {
    cleanup()
    consoleErrorSpy.mockRestore()
    delete (window as { orinDesktop?: unknown }).orinDesktop
  })

  it('exibe fallback com diagnóstico copiável, botão de logs no Electron e recupera ao tentar novamente', async () => {
    const writeText = vi.fn<(text: string) => Promise<void>>(async () => undefined)
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText },
    })
    const openLogs = vi.fn(async () => '')
    ;(window as { orinDesktop?: unknown }).orinDesktop = { openLogs }

    let shouldThrow = true
    function FlakyView() {
      if (shouldThrow) {
        throw new Error('Falha ao renderizar ?token=secret123 Bearer eySecretTokenValue123456')
      }
      return <div>Interface restaurada</div>
    }

    render(
      <AppErrorBoundary scope="app">
        <FlakyView />
      </AppErrorBoundary>,
    )

    const alert = screen.getByRole('alert')
    expect(alert.getAttribute('data-tone')).toBe('error')
    expect(alert.textContent).not.toMatch(/recarregue a página|reload the page/i)

    fireEvent.click(screen.getByRole('button', { name: 'Copiar diagnóstico' }))
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledTimes(1)
    })
    const copied = writeText.mock.calls[0]?.[0] ?? ''
    expect(copied).toContain('Orin — Diagnóstico de erro da interface')
    expect(copied).toContain('Escopo: app')
    expect(copied).not.toContain('secret123')
    expect(copied).not.toContain('eySecretTokenValue123456')

    fireEvent.click(screen.getByRole('button', { name: 'Abrir pasta de logs' }))
    expect(openLogs).toHaveBeenCalledTimes(1)

    shouldThrow = false
    fireEvent.click(screen.getByRole('button', { name: 'Tentar novamente' }))
    expect(screen.getByText('Interface restaurada')).toBeInTheDocument()
  })

  it('oculta o botão Abrir pasta de logs quando fora do Electron', () => {
    render(
      <AppErrorBoundary scope="app">
        <ThrowingChild error={new Error('Boom')} />
      </AppErrorBoundary>,
    )

    expect(screen.queryByRole('button', { name: 'Abrir pasta de logs' })).not.toBeInTheDocument()
  })

  it('renderiza estado neutro (data-tone="neutral") para ApiError 503 com retryAfter', () => {
    const unavailable = new ApiError({
      status: 503,
      code: 'service_unavailable',
      category: 'INTERNAL',
      messageKey: 'service_unavailable',
      retryable: true,
      retryAfter: 30,
    })

    render(
      <AppErrorBoundary scope="route">
        <ThrowingChild error={unavailable} />
      </AppErrorBoundary>,
    )

    const status = screen.getByRole('status')
    expect(status.getAttribute('data-tone')).toBe('neutral')
    expect(status.textContent).toContain('Serviço temporariamente indisponível')
    expect(status.textContent).toContain('30 s')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('isola erro em uma rota com RouteErrorBoundary e reseta ao navegar para outra rota', () => {
    function NavBar() {
      const navigate = useNavigate()
      return (
        <nav>
          <button type="button" onClick={() => navigate('/ok')}>Ir para OK</button>
          <button type="button" onClick={() => navigate('/broken')}>Ir para Quebrada</button>
        </nav>
      )
    }

    render(
      <MemoryRouter initialEntries={['/broken']}>
        <NavBar />
        <Routes>
          <Route
            path="/broken"
            element={
              <RouteErrorBoundary>
                <ThrowingChild error={new Error('Erro na rota')} />
              </RouteErrorBoundary>
            }
          />
          <Route
            path="/ok"
            element={
              <RouteErrorBoundary>
                <div>Rota saudável</div>
              </RouteErrorBoundary>
            }
          />
        </Routes>
      </MemoryRouter>,
    )

    expect(screen.getByRole('alert')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ir para OK' })).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: 'Ir para OK' }))
    expect(screen.getByText('Rota saudável')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('oferece botão Voltar ao início na rota com erro, navega para / e reseta o boundary (B-05)', () => {
    function BrokenChat(): never {
      throw new Error('Crash determinístico na conversa')
    }

    render(
      <MemoryRouter initialEntries={['/chats/conv_broken']}>
        <Routes>
          <Route path="/" element={<RouteErrorBoundary><div>Tela inicial do Orin</div></RouteErrorBoundary>} />
          <Route path="/chats/:conversationId" element={<RouteErrorBoundary><BrokenChat /></RouteErrorBoundary>} />
        </Routes>
      </MemoryRouter>,
    )

    expect(screen.getByRole('alert')).toBeInTheDocument()
    const homeButton = screen.getByRole('button', { name: 'Voltar ao início' })
    expect(homeButton).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Tentar novamente' })).toBeInTheDocument()

    fireEvent.click(homeButton)
    expect(screen.getByText('Tela inicial do Orin')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('buildDiagnosticText redige todos os segredos e caminhos com usuário do relatório (B-03)', () => {
    const cases: Array<[string, string, string]> = [
      ['GitHub PAT', 'Falha: ghp_1234567890abcdef1234567890abcdef1234', 'ghp_1234567890abcdef1234567890abcdef1234'],
      ['GitHub OAuth', 'Falha: gho_ABCDEF1234567890abcdef1234567890', 'gho_ABCDEF1234567890abcdef1234567890'],
      ['Underscore sk_live_', 'Falha: sk_live_9876543210abcdef123456', 'sk_live_9876543210abcdef123456'],
      ['Google API Key', 'Falha: AIzaSyD1234567890abcdefghijklmnopqrs', 'AIzaSyD1234567890abcdefghijklmnopqrs'],
      ['AWS Access Key', 'Falha: AKIAIOSFODNN7EXAMPLE', 'AKIAIOSFODNN7EXAMPLE'],
      ['JWT', 'Header: eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjMifQ.SuperSecretSig123', 'SuperSecretSig123'],
      ['Basic Auth', 'Authorization: Basic dXNlcjpzdXBlcnNlY3JldA==', 'dXNlcjpzdXBlcnNlY3JldA=='],
      ['URL userinfo', 'POST https://carlos:MinhaSenha123@api.internal/v1', 'MinhaSenha123'],
      ['JSON api_key', '{"api_key":"secret_json_val_999"}', 'secret_json_val_999'],
      ['Windows user path', 'ENOENT C:\\Users\\CarlosEduardo\\AppData\\Local\\Orin\\config.json', 'CarlosEduardo'],
      ['Unix home path', 'ENOENT /home/carloseduardo/.config/orin/token', 'carloseduardo'],
    ]

    for (const [label, msg, needle] of cases) {
      const err = new Error(msg)
      err.stack = 'Error: boom\n    at load (file:///C:/Users/CarlosEduardo/Documents/repo/a.ts:12:4)'
      const diag = buildDiagnosticText(err, 'route', null)
      expect(diag, `${label} não pode vazar`).not.toContain(needle)
      expect(diag, `${label} stack não pode vazar usuário`).not.toContain('CarlosEduardo')
      expect(diag).toContain('~/Documents/repo/a.ts:12:4')
    }
  })

  it('DesktopDeepLinkListener valida IDs antes de navegar e ignora payloads inválidos', () => {
    expect(buildConversationDeepLinkPath({ conversationId: 'conv_abc123', projectId: null })).toBe('/chats/conv_abc123')
    expect(buildConversationDeepLinkPath({ conversationId: 'conv_abc123', projectId: 'proj_1' })).toBe('/projects/proj_1/chats/conv_abc123')
    expect(buildConversationDeepLinkPath({ conversationId: '../settings' })).toBeNull()
    expect(buildConversationDeepLinkPath({ conversationId: 'conv_1', projectId: '../evil' })).toBeNull()
    expect(buildConversationDeepLinkPath({ conversationId: 'https://evil.example' })).toBeNull()

    const listeners: Array<(target: { conversationId: string; projectId?: string | null }) => void> = []
    ;(window as { orinDesktop?: unknown }).orinDesktop = {
      onOpenConversation: (cb: (target: { conversationId: string; projectId?: string | null }) => void) => {
        listeners.push(cb)
        return () => {
          const index = listeners.indexOf(cb)
          if (index >= 0) listeners.splice(index, 1)
        }
      },
    }

    function PathEcho() {
      const loc = useLocation()
      return <div data-testid="path-echo">{loc.pathname}</div>
    }

    render(
      <MemoryRouter initialEntries={['/']}>
        <DesktopDeepLinkListener />
        <PathEcho />
      </MemoryRouter>,
    )

    expect(screen.getByTestId('path-echo').textContent).toBe('/')
    // Payload malicioso ignorado
    for (const cb of listeners) cb({ conversationId: '../hack' })
    expect(screen.getByTestId('path-echo').textContent).toBe('/')

    // Payload válido navega
    for (const cb of listeners) cb({ conversationId: 'conv_42', projectId: 'proj_7' })
    return waitFor(() => {
      expect(screen.getByTestId('path-echo').textContent).toBe('/projects/proj_7/chats/conv_42')
    })
  })
})
