import { act, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  OrinProtectedSeal,
  ProtectedSurface,
  mergeProtectedSurfaceProps,
  useProtectedSurface,
} from '../../src/components/ProtectedSurface'
import { AppErrorBoundary } from '../../src/components/AppErrorBoundary'
import { AuthLayout } from '../../src/features/auth/AuthLayout'
import { CodePermissionDock } from '../../src/features/conversations/CodePermissionDock'
import { ConversationGrantsBar } from '../../src/features/conversations/ConversationGrantsBar'
import { ToolPermissionCard } from '../../src/features/conversations/ToolPermissionCard'
import { PluginInstallDialog } from '../../src/features/plugins/PluginInstallDialog'
import {
  getCustomThemeState,
  resetCustomThemeState,
  setCustomThemeState,
} from '../../src/features/themes/customThemeStore'
import type { ApiClient } from '../../src/api/client'

function ProbeSurface({
  position,
  zIndex,
  backdrop,
}: {
  position?: 'relative' | 'preserve'
  zIndex?: 'raise' | 'preserve'
  backdrop?: 'opaque' | 'transparent'
}) {
  const attrs = useProtectedSurface({ position, zIndex, backdrop })
  return (
    <section data-testid="probe" {...attrs}>
      <OrinProtectedSeal />
      <span>Protected content</span>
    </section>
  )
}

function ThrowingChild(): never {
  throw new Error('Boom during render')
}

afterEach(() => {
  resetCustomThemeState()
})

describe('ProtectedSurface and customThemeStore (Pacote 1D)', () => {
  it('is visually inert without an active custom theme (only data-orin-protected, no data-theme/accent/glass, no seal)', () => {
    expect(getCustomThemeState()).toEqual({ active: false })
    render(<ProbeSurface />)

    const el = screen.getByTestId('probe')
    expect(el.getAttribute('data-orin-protected')).toBe('')
    expect(el.hasAttribute('data-theme')).toBe(false)
    expect(el.hasAttribute('data-accent')).toBe(false)
    expect(el.hasAttribute('data-glass')).toBe(false)
    expect(screen.queryByTestId('orin-protected-seal')).toBeNull()
  })

  it('applies variant, accent, glass, option tokens, and OrinProtectedSeal reactively when a custom theme activates', () => {
    render(<ProbeSurface position="preserve" zIndex="preserve" backdrop="transparent" />)
    const el = screen.getByTestId('probe')

    act(() => {
      setCustomThemeState({
        active: true,
        variant: 'light',
        accent: 'emerald',
        glass: 'vivid',
      })
    })

    expect(el.getAttribute('data-orin-protected')).toBe('preserve-position preserve-z transparent')
    expect(el.getAttribute('data-theme')).toBe('light')
    expect(el.getAttribute('data-accent')).toBe('emerald')
    expect(el.getAttribute('data-glass')).toBe('vivid')
    expect(screen.getByTestId('orin-protected-seal')).toBeTruthy()

    act(() => {
      resetCustomThemeState()
    })

    expect(el.getAttribute('data-orin-protected')).toBe('')
    expect(el.hasAttribute('data-theme')).toBe(false)
    expect(el.hasAttribute('data-accent')).toBe(false)
    expect(el.hasAttribute('data-glass')).toBe(false)
    expect(screen.queryByTestId('orin-protected-seal')).toBeNull()
  })

  it('merges attributes without overwriting existing data-theme while inactive', () => {
    const mergedInactive = mergeProtectedSurfaceProps(
      { id: 'box', 'data-theme': 'carbon' },
      { 'data-orin-protected': '' },
    )
    expect(mergedInactive).toEqual({
      id: 'box',
      'data-theme': 'carbon',
      'data-orin-protected': '',
    })

    const mergedActive = mergeProtectedSurfaceProps(
      { id: 'box', 'data-theme': 'carbon' },
      {
        'data-orin-protected': '',
        'data-theme': 'dark',
        'data-accent': 'violet',
        'data-glass': 'standard',
      },
    )
    expect(mergedActive).toEqual({
      id: 'box',
      'data-orin-protected': '',
      'data-theme': 'dark',
      'data-accent': 'violet',
      'data-glass': 'standard',
    })
  })

  it('renders <ProtectedSurface as="main"> directly without extra wrapper elements', () => {
    const { container } = render(
      <ProtectedSurface as="main" className="custom-main">
        <p>Inside</p>
      </ProtectedSurface>,
    )
    const main = container.firstElementChild
    expect(main?.tagName).toBe('MAIN')
    expect(main?.className).toBe('custom-main')
    expect(main?.hasAttribute('data-orin-protected')).toBe(true)
  })

  it('marks key real surfaces on their exact target elements without adding extra wrappers', () => {
    // 1. ToolPermissionCard
    const { unmount: unmountTool } = render(
      <ToolPermissionCard
        request={{
          requestId: 'req-1',
          toolName: 'Bash',
          command: 'ls -la',
        }}
      />,
    )
    const toolCard = screen.getByTestId('tool-permission-card')
    expect(toolCard.hasAttribute('data-orin-protected')).toBe(true)
    expect(screen.queryByTestId('orin-protected-seal')).toBeNull()

    act(() => {
      setCustomThemeState({ active: true, variant: 'dark', accent: 'violet', glass: 'standard' })
    })
    expect(toolCard.getAttribute('data-theme')).toBe('dark')
    expect(screen.getByTestId('orin-protected-seal')).toBeTruthy()
    unmountTool()

    // 2. CodePermissionDock protects direct child .code-perm-dock-wrap with transparent backdrop
    const { container: dockContainer, unmount: unmountDock } = render(
      <CodePermissionDock
        requests={[{ requestId: 'req-2', toolName: 'Bash', command: 'echo hi' }]}
        onResolve={vi.fn()}
      />,
    )
    const dockWrap = dockContainer.querySelector('.code-perm-dock-wrap')
    expect(dockWrap?.getAttribute('data-orin-protected')).toBe('transparent')
    expect(dockWrap?.getAttribute('data-theme')).toBe('dark')
    expect(screen.getByTestId('orin-protected-seal')).toBeTruthy()
    unmountDock()

    // 3. ConversationGrantsBar
    const { unmount: unmountGrants } = render(
      <ConversationGrantsBar
        grants={[
          {
            grant_id: 'g1',
            tool_name: 'Bash',
            specifier: 'git status',
            rule_text: 'Bash(git status)',
            workspace_root: '',
            mcp_server: '',
            created_at: '2026-12-22T00:00:00Z',
          },
        ]}
        onRevoke={vi.fn(async () => undefined)}
      />,
    )
    expect(screen.getByTestId('conversation-grants-bar').getAttribute('data-theme')).toBe('dark')
    unmountGrants()

    // 4. PluginInstallDialog protects inner .plugin-dialog, NEVER the outer backdrop
    const fakeClient = {} as ApiClient
    const { container: dlgContainer, unmount: unmountDlg } = render(
      <PluginInstallDialog client={fakeClient} onClose={vi.fn()} onInstalled={vi.fn()} />,
    )
    const backdrop = dlgContainer.querySelector('.plugin-dialog__backdrop')
    const panel = dlgContainer.querySelector('.plugin-dialog')
    expect(backdrop?.hasAttribute('data-orin-protected')).toBe(false)
    expect(panel?.hasAttribute('data-orin-protected')).toBe(true)
    expect(panel?.getAttribute('data-theme')).toBe('dark')
    unmountDlg()

    // 5. AuthLayout protects root .auth-page
    const { container: authContainer, unmount: unmountAuth } = render(
      <AuthLayout title="Entrar">
        <form>
          <input type="password" aria-label="Senha" />
        </form>
      </AuthLayout>,
    )
    const authPage = authContainer.querySelector('.auth-page')
    expect(authPage?.hasAttribute('data-orin-protected')).toBe(true)
    expect(authPage?.getAttribute('data-theme')).toBe('dark')
    unmountAuth()

    // 6. AppErrorBoundary protects error screen
    const spy = vi.spyOn(console, 'error').mockImplementation(() => undefined)
    try {
      const { container: errContainer, unmount: unmountErr } = render(
        <AppErrorBoundary scope="route">
          <ThrowingChild />
        </AppErrorBoundary>,
      )
      const errMain = errContainer.querySelector('main')
      expect(errMain?.hasAttribute('data-orin-protected')).toBe(true)
      expect(errMain?.getAttribute('data-theme')).toBe('dark')
      unmountErr()
    } finally {
      spy.mockRestore()
    }
  })
})
