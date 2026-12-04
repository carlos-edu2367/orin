import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { LegacySettingsRedirect, routes, type RouteDefinition } from '../../src/app/routes'
import { SETTINGS_HUBS } from '../../src/features/settings/hubs'
import { SETTINGS_GROUPS, settingsItems } from '../../src/features/settings/sections'

function collectRoutePaths(list: RouteDefinition[]): Set<string | undefined> {
  const paths = new Set<string | undefined>()
  for (const route of list) {
    if (route.path) paths.add(route.path)
    if (route.children) {
      for (const childPath of collectRoutePaths(route.children)) paths.add(childPath)
    }
  }
  return paths
}

function LocationProbe() {
  const loc = useLocation()
  return <div data-testid="location-probe">{`${loc.pathname}${loc.search}${loc.hash}`}</div>
}

describe('settings route composition', () => {
  it('registers all 6 canonical hubs, every declarative section path, and no removed advanced section', () => {
    const paths = collectRoutePaths(routes)
    for (const hub of SETTINGS_HUBS) expect(paths).toContain(hub.path)
    for (const item of settingsItems()) expect(paths).toContain(item.path)
    expect(SETTINGS_GROUPS.flatMap((group) => group.items).map((item) => item.id)).not.toContain('advanced')
    expect(paths).toContain('/settings/providers/:provider')
    expect(paths).toContain('/settings/skills/:skillId')
  })

  it('keeps compatibility aliases and redirects in the route table', () => {
    const paths = collectRoutePaths(routes)
    expect([...paths]).toEqual(
      expect.arrayContaining([
        '/settings',
        '/settings/omniroute',
        '/settings/agents',
        '/settings/voice',
        '/settings/security',
        '/providers',
        '/skills',
        '/schedules',
      ]),
    )
  })

  it('preserves query parameters and converts :skillId on legacy settings redirects', () => {
    render(
      <MemoryRouter initialEntries={['/settings/skills/code-review?conversation=conv-123']}>
        <Routes>
          <Route
            path="/settings/skills/:skillId"
            element={<LegacySettingsRedirect hub="capabilities" anchor="skills" skillParam />}
          />
          <Route path="/settings/capabilities" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>,
    )

    expect(screen.getByTestId('location-probe')).toHaveTextContent(
      '/settings/capabilities?conversation=conv-123&skill=code-review#skills',
    )
  })
})
