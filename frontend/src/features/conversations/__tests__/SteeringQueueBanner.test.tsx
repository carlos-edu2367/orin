import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import { SteeringQueueBanner } from '../SteeringQueueBanner'

describe('SteeringQueueBanner (R-73)', () => {
  it('renders nothing when turn is not running or queue is empty', () => {
    const { container, rerender } = render(
      <SteeringQueueBanner running={false} queuedCount={2} queuedPreview="Oi" onInterruptAndResend={vi.fn()} />,
    )
    expect(container.firstChild).toBeNull()

    rerender(
      <SteeringQueueBanner running={true} queuedCount={0} queuedPreview="" onInterruptAndResend={vi.fn()} />,
    )
    expect(container.firstChild).toBeNull()
  })

  it('shows clear queue notice and triggers Interrupt and Resend action', () => {
    const onInterruptAndResend = vi.fn()
    render(
      <SteeringQueueBanner
        running={true}
        queuedCount={2}
        queuedPreview="Pare isso e corrija o endpoint /v1/health"
        onInterruptAndResend={onInterruptAndResend}
      />,
    )

    const banner = screen.getByTestId('steering-queue-banner')
    expect(banner).toHaveTextContent('2 mensagens na fila')
    expect(screen.getByTestId('steering-queue-preview')).toHaveTextContent('Pare isso e corrija o endpoint /v1/health')

    const button = screen.getByTestId('steering-interrupt-and-resend')
    expect(button).toHaveTextContent('Interromper e reenviar')
    fireEvent.click(button)
    expect(onInterruptAndResend).toHaveBeenCalledTimes(1)
  })
})
