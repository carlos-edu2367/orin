import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { OllamaSetup } from '../OllamaSetup'

afterEach(() => {
  cleanup()
})

const BASE_PROPS = {
  mode: 'local' as const,
  enabled: true,
  apiKey: '',
  baseUrl: 'http://localhost:11434',
  action: { pending: false, error: null, kind: null },
  canRevoke: true,
  bootstrap: { status: 'ready' as const, csrfToken: 'tok-1' },
  connection: null,
  onModeChange: vi.fn(),
  onTest: vi.fn(),
  onSave: vi.fn(),
  onRevoke: vi.fn(),
  onApiKeyChange: vi.fn(),
  onBaseUrlChange: vi.fn(),
  onEnabledChange: vi.fn(),
}

describe('OllamaSetup — configuração de num_ctx na UI', () => {
  it('permite escolher presets de contexto (16k, 32k, Auto) e valida faixa 4.096..262.144', async () => {
    const user = userEvent.setup()
    const onSaveNumCtx = vi.fn().mockResolvedValue(undefined)

    render(<OllamaSetup {...BASE_PROPS} numCtx={null} onSaveNumCtx={onSaveNumCtx} />)

    await user.click(screen.getByRole('button', { name: '16k' }))
    expect(onSaveNumCtx).toHaveBeenCalledWith(16384)

    const input = screen.getByLabelText(/Janela de contexto \(num_ctx\)/i)
    await user.clear(input)
    await user.type(input, '2048')
    await user.click(screen.getByRole('button', { name: /Aplicar contexto/i }))

    expect(screen.getByRole('alert')).toHaveTextContent(/4\.096.*262\.144/)
    expect(onSaveNumCtx).toHaveBeenCalledTimes(1)

    await user.clear(input)
    await user.type(input, '49152')
    await user.click(screen.getByRole('button', { name: /Aplicar contexto/i }))
    expect(onSaveNumCtx).toHaveBeenLastCalledWith(49152)

    await user.click(screen.getByRole('button', { name: /Auto \(32k\)/i }))
    expect(onSaveNumCtx).toHaveBeenLastCalledWith(null)
  })
})
