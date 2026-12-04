import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { SettingsNav } from '../../src/features/settings/SettingsNav'
import { SETTINGS_HUBS } from '../../src/features/settings/hubs'

function renderNav(pathname: string, badges = {}) {
  return render(
    <MemoryRouter initialEntries={[pathname]}>
      <SettingsNav badges={badges} />
    </MemoryRouter>,
  )
}

describe('SettingsNav', () => {
  it('renders the 6 canonical hubs and marks the active hub including provider detail routes', () => {
    renderNav('/settings/providers/openai')
    expect(screen.getByRole('navigation', { name: 'Settings' })).toBeInTheDocument()
    for (const hub of SETTINGS_HUBS) {
      expect(screen.getByTestId(`settings-hub-tab-${hub.id}`)).toBeInTheDocument()
    }
    expect(screen.getByTestId('settings-hub-tab-ai-models')).toHaveAttribute('aria-current', 'page')
    expect(screen.getByTestId('settings-hub-tab-capabilities')).not.toHaveAttribute('aria-current')
  })

  it('aggregates badge counts and renders a labelled pending marker on the hub', () => {
    renderNav('/settings/general', {
      skills: { value: '18' },
      mcp: { value: '2', pending: true },
    })
    const capabilitiesLink = screen.getByTestId('settings-hub-tab-capabilities')
    expect(within(capabilitiesLink).getByText('20')).toBeInTheDocument()
    expect(within(capabilitiesLink).getByLabelText('Attention needed')).toBeInTheDocument()
  })

  it('does not render an unknown badge as zero', () => {
    renderNav('/settings/general')
    expect(
      within(screen.getByTestId('settings-hub-tab-capabilities')).queryByTestId('settings-nav-badge'),
    ).toBeNull()
  })
})
