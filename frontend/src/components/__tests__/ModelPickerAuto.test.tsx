import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it, vi } from 'vitest'
import { PROVIDER_NAMES } from '../../api/providers'
import { ModelPicker } from '../ModelPicker'

describe('ModelPicker — Auto (Smart)', () => {
  it('shows Auto (Smart) at the top of the model list and selects provider=auto / modelId=auto', async () => {
    const onProviderChange = vi.fn()
    const onModelChange = vi.fn()
    const user = userEvent.setup()

    render(
      <MemoryRouter>
        <ModelPicker
          providers={[...PROVIDER_NAMES]}
          provider="openrouter"
          onProviderChange={onProviderChange}
          models={[]}
          modelId=""
          onModelChange={onModelChange}
          sharedPoolReady
        />
      </MemoryRouter>,
    )

    // With sharedPoolReady=true, no "Configurar provider" warning link is shown and trigger is enabled
    expect(screen.queryByRole('link', { name: /Configurar provider/i })).not.toBeInTheDocument()
    const modelTrigger = screen.getByTestId('model-picker-model-trigger')
    expect(modelTrigger).not.toBeDisabled()

    await user.click(modelTrigger)
    const autoOption = await screen.findByTestId('model-picker-auto-option')
    expect(autoOption).toHaveTextContent('Auto (Smart)')
    expect(autoOption).toHaveTextContent(/Shared AI Pool/i)
    expect(autoOption).toHaveTextContent('Shared Pool pronto')

    await user.click(autoOption)
    expect(onProviderChange).toHaveBeenCalledWith('auto')
    expect(onModelChange).toHaveBeenCalledWith('auto')
  })

  it('displays Auto / Auto (Smart) labels when provider=auto and modelId=auto are active', () => {
    render(
      <MemoryRouter>
        <ModelPicker
          providers={[...PROVIDER_NAMES]}
          provider="auto"
          onProviderChange={vi.fn()}
          models={[]}
          modelId="auto"
          onModelChange={vi.fn()}
          sharedPoolReady
        />
      </MemoryRouter>,
    )

    expect(screen.getByTestId('model-picker-provider-trigger')).toHaveTextContent('Auto')
    expect(screen.getByTestId('model-picker-model-trigger')).toHaveTextContent('Auto (Smart)')
    expect(screen.queryByRole('link', { name: /Configurar provider/i })).not.toBeInTheDocument()
  })
})
