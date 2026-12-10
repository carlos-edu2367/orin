import { cleanup, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { ModelPicker } from '../ModelPicker'
import agentosCss from '../../styles/agentos.css?raw'
import chatHeaderCss from '../../features/conversations/header/chatHeader.css?raw'

afterEach(() => {
  cleanup()
})

describe('ModelPicker header popover positioning', () => {
  it('keeps .canvas-header__center overflow visible so the dropdown opens downward without clipping', () => {
    expect(agentosCss).toMatch(/\.canvas-header__center\s*\{[^}]*overflow:\s*visible;/)
    expect(chatHeaderCss).toMatch(/\.canvas-header\.canvas-header--glass\s+\.canvas-header__center\s*\{[^}]*overflow:\s*visible;/)
    expect(chatHeaderCss).toMatch(/\.chat-header-center-pill\s+\.picker-panel\s*\{[^}]*top:\s*calc\(100%\s*\+\s*8px\);[^}]*bottom:\s*auto;/)
  })

  it('focuses the model search input with preventScroll: true so ancestor containers never scroll upward', async () => {
    const user = userEvent.setup()
    const focusSpy = vi.spyOn(HTMLInputElement.prototype, 'focus')
    render(
      <MemoryRouter>
        <ModelPicker
          providers={['anthropic', 'ollama']}
          provider="ollama"
          onProviderChange={vi.fn()}
          models={[
            {
              provider: 'ollama',
              model_id: 'qwen3.5:9b',
              display_name: 'qwen3.5:9b',
              context_window: 262144,
              capabilities: ['completion', 'tools'],
              input_modalities: ['text'],
              output_modalities: ['text'],
              pricing: null,
              is_favorite: false,
              is_custom: false,
              refreshed_at: null,
              route_kind: 'model',
            },
          ]}
          modelId="qwen3.5:9b"
          onModelChange={vi.fn()}
        />
      </MemoryRouter>,
    )

    await user.click(screen.getByTestId('model-picker-model-trigger'))
    const search = await screen.findByPlaceholderText('Filtrar modelos')
    expect(search).toBeInTheDocument()
    expect(focusSpy).toHaveBeenCalledWith({ preventScroll: true })
    focusSpy.mockRestore()
  })
})
