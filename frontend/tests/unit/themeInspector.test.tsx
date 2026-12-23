import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ThemeInspector } from '../../src/features/themes/inspector/ThemeInspector'
import { I18nProvider } from '../../src/i18n'

function mockBox(el: Element, rect: { left: number; top: number; width: number; height: number }) {
  Object.defineProperty(el, 'getBoundingClientRect', {
    configurable: true,
    value: () => ({
      left: rect.left,
      top: rect.top,
      width: rect.width,
      height: rect.height,
      right: rect.left + rect.width,
      bottom: rect.top + rect.height,
      x: rect.left,
      y: rect.top,
      toJSON: () => ({}),
    }),
  })
}

afterEach(() => {
  document.documentElement.removeAttribute('data-theme-inspector-active')
})

describe('ThemeInspector', () => {
  it('renders nothing and intercepts nothing when inactive', () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()
    const btnClick = vi.fn()

    render(
      <I18nProvider initialLocale="pt-BR">
        <button type="button" className="button" onClick={btnClick}>
          Ação
        </button>
        <ThemeInspector active={false} onPick={onPick} onCancel={onCancel} />
      </I18nProvider>,
    )

    fireEvent.click(screen.getByRole('button', { name: 'Ação' }))
    expect(btnClick).toHaveBeenCalledTimes(1)
    expect(onPick).not.toHaveBeenCalled()
    expect(document.documentElement.hasAttribute('data-theme-inspector-active')).toBe(false)
  })

  it('highlights the part under cursor, shows its name, and captures pointerdown/mousedown/click so NOTHING fires', () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()
    const onPointerDown = vi.fn()
    const onMouseDown = vi.fn()
    const onClick = vi.fn()

    render(
      <I18nProvider initialLocale="pt-BR">
        <div className="workspace-shell">
          <button
            type="button"
            className="button button--primary"
            onPointerDown={onPointerDown}
            onMouseDown={onMouseDown}
            onClick={onClick}
          >
            Enviar
          </button>
        </div>
        <ThemeInspector active={true} onPick={onPick} onCancel={onCancel} />
      </I18nProvider>,
    )

    const btn = screen.getByRole('button', { name: 'Enviar' })
    mockBox(btn, { left: 40, top: 80, width: 120, height: 36 })

    fireEvent.pointerMove(btn, { clientX: 60, clientY: 90 })
    const label = screen.getByTestId('theme-inspector-label')
    expect(label).toHaveTextContent(/botão principal/i)

    fireEvent.pointerDown(btn)
    fireEvent.mouseDown(btn)
    fireEvent.mouseUp(btn)
    fireEvent.click(btn)

    expect(onPointerDown).not.toHaveBeenCalled()
    expect(onMouseDown).not.toHaveBeenCalled()
    expect(onClick).not.toHaveBeenCalled()
    expect(onPick).toHaveBeenCalledTimes(1)
    expect(onPick).toHaveBeenCalledWith('button-primary')
  })

  it('cancels on Escape in capture phase without propagating to editor or settings modals', () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()
    const settingsEscSpy = vi.fn()

    const handleSettingsKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') settingsEscSpy()
    }
    window.addEventListener('keydown', handleSettingsKey)

    try {
      render(
        <I18nProvider initialLocale="pt-BR">
          <ThemeInspector active={true} onPick={onPick} onCancel={onCancel} />
        </I18nProvider>,
      )

      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onCancel).toHaveBeenCalledTimes(1)
      expect(settingsEscSpy).not.toHaveBeenCalled()
    } finally {
      window.removeEventListener('keydown', handleSettingsKey)
    }
  })

  it('navigates visible inspectable parts by keyboard (Arrow/Tab) and picks on Enter', () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()

    render(
      <I18nProvider initialLocale="pt-BR">
        <header className="canvas-header" data-testid="hdr">
          Header
        </header>
        <div className="composer__surface" data-testid="cmp">
          Composer
        </div>
        <button type="button" className="button" data-testid="btn">
          Btn
        </button>
        <ThemeInspector active={true} onPick={onPick} onCancel={onCancel} />
      </I18nProvider>,
    )

    mockBox(screen.getByTestId('hdr'), { left: 0, top: 0, width: 800, height: 52 })
    mockBox(screen.getByTestId('cmp'), { left: 20, top: 400, width: 600, height: 80 })
    mockBox(screen.getByTestId('btn'), { left: 40, top: 500, width: 100, height: 32 })

    fireEvent.keyDown(window, { key: 'ArrowDown' })
    expect(screen.getByTestId('theme-inspector-label')).toHaveTextContent(/cabeçalho/i)

    fireEvent.keyDown(window, { key: 'Tab' })
    expect(screen.getByTestId('theme-inspector-label')).toHaveTextContent(/campo de mensagem|composer/i)

    fireEvent.keyDown(window, { key: 'Enter' })
    expect(onPick).toHaveBeenCalledWith('composer')
  })

  it('ignores protected surfaces (never highlights, still blocks clicks) and ignores data-theme-editor', () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()
    const approveClick = vi.fn()
    const editorClick = vi.fn()

    render(
      <I18nProvider initialLocale="pt-BR">
        <section className="approval-card" data-orin-protected="">
          <button type="button" className="button approval-card__submit" onClick={approveClick}>
            Aprovar
          </button>
        </section>
        <aside data-theme-editor="true">
          <button type="button" className="button" onClick={editorClick}>
            No editor
          </button>
        </aside>
        <ThemeInspector active={true} onPick={onPick} onCancel={onCancel} />
      </I18nProvider>,
    )

    const approveBtn = screen.getByRole('button', { name: 'Aprovar' })
    mockBox(approveBtn, { left: 20, top: 20, width: 100, height: 32 })
    fireEvent.pointerMove(approveBtn, { clientX: 50, clientY: 30 })
    expect(screen.queryByTestId('theme-inspector-label')).not.toBeInTheDocument()

    // Clicking protected button while inspector is active must NOT pick AND must NOT approve!
    fireEvent.pointerDown(approveBtn)
    fireEvent.click(approveBtn)
    expect(approveClick).not.toHaveBeenCalled()
    expect(onPick).not.toHaveBeenCalled()

    // Editor panel is ignored: no highlight, and clicks inside editor pass through normally
    const editorBtn = screen.getByRole('button', { name: 'No editor' })
    mockBox(editorBtn, { left: 900, top: 20, width: 100, height: 32 })
    fireEvent.pointerMove(editorBtn, { clientX: 950, clientY: 30 })
    expect(screen.queryByTestId('theme-inspector-label')).not.toBeInTheDocument()
    fireEvent.click(editorBtn)
    expect(editorClick).toHaveBeenCalledTimes(1)
    expect(onPick).not.toHaveBeenCalled()
  })

  it('prioritizes structural landmark header over utility chip class on the same element', () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()

    render(
      <I18nProvider initialLocale="pt-BR">
        <header className="topbar orin-glass-pill" data-testid="settings-hdr">
          Configurações
        </header>
        <ThemeInspector active={true} onPick={onPick} onCancel={onCancel} />
      </I18nProvider>,
    )

    const hdr = screen.getByTestId('settings-hdr')
    mockBox(hdr, { left: 10, top: 10, width: 900, height: 52 })
    fireEvent.pointerMove(hdr, { clientX: 100, clientY: 24 })
    expect(screen.getByTestId('theme-inspector-label')).toHaveTextContent(/cabeçalho/i)
    fireEvent.click(hdr)
    expect(onPick).toHaveBeenCalledWith('header')
  })

  it('cleans up all capture listeners and html attributes on unmount', () => {
    const onPick = vi.fn()
    const onCancel = vi.fn()
    const btnClick = vi.fn()

    const { unmount } = render(
      <I18nProvider initialLocale="pt-BR">
        <button type="button" className="button" onClick={btnClick}>
          Depois
        </button>
        <ThemeInspector active={true} onPick={onPick} onCancel={onCancel} />
      </I18nProvider>,
    )

    expect(document.documentElement.getAttribute('data-theme-inspector-active')).toBe('true')
    unmount()
    expect(document.documentElement.hasAttribute('data-theme-inspector-active')).toBe(false)

    // Mount a fresh button and verify clicks are not captured anymore
    render(
      <button type="button" className="button" onClick={btnClick}>
        Livre
      </button>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Livre' }))
    expect(btnClick).toHaveBeenCalledTimes(1)
  })
})
