import { describe, expect, it } from 'vitest'
import { routes, type RouteDefinition } from '../../src/app/routes'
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

describe('settings route composition', () => {
  it('has a route for every declarative section and no legacy section', () => {
    const paths = collectRoutePaths(routes)
    for (const item of settingsItems()) expect(paths).toContain(item.path)
    expect(SETTINGS_GROUPS.flatMap((group) => group.items).map((item) => item.id)).not.toContain('advanced')
    expect(paths).toContain('/settings/providers/:provider')
    expect(paths).toContain('/settings/skills/:skillId')
  })

  it('keeps compatibility aliases and redirects in the route table', () => {
    const paths = collectRoutePaths(routes)
    expect([...paths]).toEqual(expect.arrayContaining(['/settings/omniroute', '/settings/agents', '/providers', '/skills', '/schedules']))
  })
})
