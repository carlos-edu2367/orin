import type { ReactNode } from 'react'
import { useMemo } from 'react'
import { Navigate, useLocation, useNavigate, useParams } from 'react-router-dom'
import { createBrowserApiClient } from '../api/client'
import { isProviderName } from '../api/providers'
import { ChatPage } from '../features/conversations/ChatPage'
import { ExecutionPage } from '../features/executions/ExecutionPage'
import { ExecutionRoute } from '../features/executions/ExecutionRoute'
import { collaborationFixtureEvents, fixtureExecutions } from '../features/executions/fixtures'
import { MemoryPage } from '../features/memory/MemoryPage'
import { OnboardingWizard } from '../features/onboarding/OnboardingWizard'
import { OrinPcPage } from '../features/orin-pc/OrinPcPage'
import { OrinPcScreenPage } from '../features/orin-pc/OrinPcScreenPage'
import { PipelineRunPage } from '../features/pipelines/PipelineRunView'
import { PipelinesPage } from '../features/pipelines/PipelinesPage'
import { ProjectPage } from '../features/projects/ProjectPage'
import { ProjectsGalleryPage } from '../features/projects/ProjectsGalleryPage'
import { PulseManagePage } from '../features/pulse/PulseManagePage'
import { PulseWorkspacePage } from '../features/pulse/PulseWorkspacePage'
import { NewCustomProvider } from '../features/providers/NewCustomProvider'
import { NEW_CUSTOM_PROVIDER } from '../features/providers/newCustomProviderPath'
import { ProviderDetail } from '../features/providers/ProviderDetail'
import { ProvidersSection } from '../features/providers/ProvidersSection'
import { SchedulesPage } from '../features/schedules/SchedulesPage'
import { IntegrationsHubPage } from '../features/settings/IntegrationsHubPage'
import { LibraryHubPage } from '../features/settings/LibraryHubPage'
import { SettingsShell } from '../features/settings/SettingsShell'
import { UnifiedSettingsCenter } from '../features/settings/UnifiedSettingsCenter'
import { SETTINGS_HUBS, type SettingsHubId } from '../features/settings/hubs'
import { useSettingsBadges } from '../features/settings/useSettingsBadges'
import { Home } from './Home'
import { WorkspaceShell } from './WorkspaceShell'
import { useSession } from './useSession'

export type RouteDefinition =
  | {
      index: true
      path?: undefined
      element: ReactNode
      errorElement?: ReactNode
      children?: undefined
    }
  | {
      index?: false
      path?: string
      element: ReactNode
      errorElement?: ReactNode
      children?: RouteDefinition[]
    }

export const routes: RouteDefinition[] = [
  // Persistent WorkspaceShell parent layout (Etapa 3.18 / R-45): navigating between
  // work pages never remounts WorkspaceShell or duplicates OrinActivityCenter.
  {
    element: <WorkspaceShell />,
    children: [
      { path: '/', element: <Home /> },
      { path: '/pulse', element: <PulseWorkspacePage /> },
      { path: '/pulse/manage', element: <PulseManagePage /> },
      { path: '/pulse/:pulseId', element: <PulseWorkspacePage /> },
      { path: '/pulse/:pulseId/manage', element: <PulseManagePage /> },
      { path: '/orin-pc', element: <OrinPcPage /> },
      { path: '/friend', element: <Navigate to="/pulse" replace /> },
      { path: '/projects', element: <ProjectsGalleryPage /> },
      { path: '/projects/:projectId/new', element: <Home /> },
      { path: '/chats/:conversationId', element: <ConversationRoute /> },
      { path: '/chats/:conversationId/overview', element: <ConversationRoute /> },
      { path: '/projects/:projectId/chats/:conversationId', element: <ConversationRoute /> },
      { path: '/projects/:projectId/chats/:conversationId/overview', element: <ConversationRoute /> },
      { path: '/projects/:projectId', element: <ProjectPage /> },
      { path: '/projects/:projectId/memory', element: <ProjectMemoryRoute /> },
      { path: '/pipelines', element: <PipelinesPage /> },
      { path: '/pipelines/runs/:runId', element: <PipelineRunPage /> },
      { path: '/projects/:projectId/pipelines', element: <PipelinesPage /> },
      { path: '/projects/:projectId/pipelines/runs/:runId', element: <PipelineRunPage /> },
      { path: '/library', element: <LibraryHubPage /> },
      { path: '/library/:tab', element: <LibraryHubPage /> },
      { path: '/library/:tab/:itemId', element: <LibraryHubPage /> },
      { path: '/memory', element: <LibraryHubPage activeTab="memory" /> },
      { path: '/integrations', element: <IntegrationsHubPage /> },
      { path: '/integrations/:tab', element: <IntegrationsHubPage /> },
      { path: '/integrations/providers/:provider', element: <IntegrationsHubPage /> },
      { path: '/connections', element: <IntegrationsHubPage initialTab="mcp" /> },
      { path: '/schedules', element: <SchedulesPage embedded /> },
    ],
  },
  // Standalone routes outside WorkspaceShell (onboarding, Orin PC screen, 6 canonical Settings Hubs, legacy redirects, execution fixtures)
  { path: '/orin-pc/screen', element: <OrinPcScreenPage /> },
  { path: '/onboarding', element: <OnboardingWizard /> },

  // 6 Canonical Settings Hubs (Orin 1.0.0)
  { path: '/settings/general', element: <SettingsHubRoute hub="general" /> },
  { path: '/settings/pulse-voice', element: <SettingsHubRoute hub="pulse-voice" /> },
  { path: '/settings/ai-models', element: <SettingsHubRoute hub="ai-models" /> },
  { path: '/settings/channels-mobile', element: <SettingsHubRoute hub="channels-mobile" /> },
  { path: '/settings/capabilities', element: <SettingsHubRoute hub="capabilities" /> },
  { path: '/settings/privacy-server', element: <SettingsHubRoute hub="privacy-server" /> },

  // Dedicated provider detail drawer preserved intact
  { path: '/settings/providers/:provider', element: <ProviderSettingsRoute /> },

  // Legacy Settings redirects preserving query params & :skillId
  { path: '/settings', element: <LegacySettingsRedirect hub="general" /> },
  { path: '/settings/background', element: <LegacySettingsRedirect hub="general" anchor="background" /> },
  { path: '/settings/about', element: <LegacySettingsRedirect hub="general" anchor="about" /> },

  { path: '/settings/characters', element: <LegacySettingsRedirect hub="pulse-voice" anchor="characters" /> },
  { path: '/settings/voice', element: <LegacySettingsRedirect hub="pulse-voice" anchor="voice" /> },
  { path: '/settings/memory', element: <LegacySettingsRedirect hub="pulse-voice" anchor="memory" /> },

  { path: '/settings/providers', element: <LegacySettingsRedirect hub="ai-models" anchor="providers" /> },
  { path: '/settings/omniroute', element: <LegacySettingsRedirect hub="ai-models" anchor="providers" /> },
  { path: '/settings/vision', element: <LegacySettingsRedirect hub="ai-models" anchor="vision" /> },
  { path: '/settings/media', element: <LegacySettingsRedirect hub="ai-models" anchor="media" /> },
  { path: '/settings/quota-effort', element: <LegacySettingsRedirect hub="ai-models" anchor="quota-effort" /> },
  { path: '/settings/web-search', element: <LegacySettingsRedirect hub="ai-models" anchor="web-search" /> },

  {
    path: '/settings/devices-access',
    element: (
      <ServerSessionSettingsRoute>
        <LegacySettingsRedirect hub="channels-mobile" anchor="mobile-devices" />
      </ServerSessionSettingsRoute>
    ),
  },

  { path: '/settings/skills', element: <LegacySettingsRedirect hub="capabilities" anchor="skills" /> },
  { path: '/settings/skills/:skillId', element: <LegacySettingsRedirect hub="capabilities" anchor="skills" skillParam /> },
  { path: '/settings/mcp', element: <LegacySettingsRedirect hub="capabilities" anchor="mcp" /> },
  { path: '/settings/plugins', element: <LegacySettingsRedirect hub="capabilities" anchor="plugins" /> },
  { path: '/settings/schedules', element: <LegacySettingsRedirect hub="capabilities" anchor="schedules" /> },
  { path: '/settings/orchestration', element: <LegacySettingsRedirect hub="capabilities" anchor="orchestration" /> },
  { path: '/settings/agents', element: <LegacySettingsRedirect hub="capabilities" anchor="agents" /> },
  { path: '/settings/hooks', element: <LegacySettingsRedirect hub="capabilities" anchor="hooks" /> },
  { path: '/settings/mcp-scopes', element: <LegacySettingsRedirect hub="capabilities" anchor="mcp-scopes" /> },
  { path: '/settings/output-styles', element: <LegacySettingsRedirect hub="capabilities" anchor="output-styles" /> },
  { path: '/settings/keybindings', element: <LegacySettingsRedirect hub="capabilities" anchor="keybindings" /> },

  { path: '/settings/permissions', element: <LegacySettingsRedirect hub="privacy-server" anchor="permissions" /> },
  { path: '/settings/security', element: <LegacySettingsRedirect hub="privacy-server" anchor="security" /> },
  { path: '/settings/workspace', element: <LegacySettingsRedirect hub="privacy-server" anchor="workspace" /> },
  { path: '/settings/trusted-folders', element: <LegacySettingsRedirect hub="privacy-server" anchor="trusted-folders" /> },
  { path: '/settings/browser', element: <LegacySettingsRedirect hub="privacy-server" anchor="browser" /> },
  {
    path: '/settings/users',
    element: (
      <AdminSettingsRoute>
        <LegacySettingsRedirect hub="privacy-server" anchor="people-pool" />
      </AdminSettingsRoute>
    ),
  },

  { path: '/providers', element: <Navigate to="/integrations/providers" replace /> },
  { path: '/skills', element: <Navigate to="/library/skills" replace /> },
  { path: '/skills/:skillId', element: <Navigate to="/library/skills" replace /> },

  // Deterministic execution fixtures. They render the legacy execution surface
  // without a backend and exist for visual/a11y regression runs only.
  { path: '/execution/fixture-running', element: <ExecutionPage execution={fixtureExecutions.running} /> },
  { path: '/execution/fixture-waiting', element: <ExecutionPage execution={fixtureExecutions.waiting} /> },
  { path: '/execution/fixture-completed', element: <ExecutionPage execution={fixtureExecutions.completed} /> },
  { path: '/execution/fixture-failed', element: <ExecutionPage execution={fixtureExecutions.failed} /> },
  { path: '/execution/fixture-cancelled', element: <ExecutionPage execution={fixtureExecutions.cancelled} /> },
  { path: '/execution/fixture-collaborating', element: <ExecutionPage execution={fixtureExecutions.running} events={collaborationFixtureEvents} /> },
  { path: '/execution/:executionId', element: <ExecutionRoute /> },
]

export const appRoutes = routes

function ProjectMemoryRoute() {
  const { projectId = '' } = useParams()
  return <MemoryPage projectId={projectId} />
}

function ConversationRoute() {
  const { conversationId = '', projectId = '' } = useParams()
  // Switching conversations must not leave a previous transcript visible while
  // the next snapshot is still loading. Toggling the overview keeps this key.
  return <ChatPage key={`${projectId}:${conversationId}`} />
}

function SettingsHubRoute({ hub }: { hub: SettingsHubId }) {
  const badges = useSettingsBadges()
  return (
    <SettingsShell badges={badges}>
      <UnifiedSettingsCenter mode="page" activeHub={hub} badges={badges} hideRail />
    </SettingsShell>
  )
}

export function LegacySettingsRedirect({
  hub,
  anchor,
  skillParam = false,
}: {
  hub: SettingsHubId
  anchor?: string
  skillParam?: boolean
}) {
  const location = useLocation()
  const { skillId } = useParams()
  const hubDef = SETTINGS_HUBS.find((item) => item.id === hub) ?? SETTINGS_HUBS[0]
  const params = new URLSearchParams(location.search)

  if (skillParam && skillId) {
    params.set('skill', skillId)
  }

  const search = params.toString()
  const hash = anchor ? `#${anchor}` : location.hash
  const target = `${hubDef.path}${search ? `?${search}` : ''}${hash}`
  return <Navigate to={target} replace />
}

function AdminSettingsRoute({ children }: { children: ReactNode }) {
  const session = useSession()
  if (!session.isAdmin || !session.capabilities.user_admin) {
    return <Navigate to="/settings/general" replace />
  }
  return <>{children}</>
}

function ServerSessionSettingsRoute({ children }: { children: ReactNode }) {
  const session = useSession()
  if (!session.capabilities.user_admin) {
    return <Navigate to="/settings/general" replace />
  }
  return <>{children}</>
}

function ProviderSettingsRoute() {
  const { provider: rawProvider } = useParams()
  const navigate = useNavigate()
  const client = useMemo(() => createBrowserApiClient(), [])
  const location = useLocation()
  const provider = isProviderName(rawProvider) ? rawProvider : null
  const creating = rawProvider === NEW_CUSTOM_PROVIDER
  const badges = useSettingsBadges()
  const { capabilities } = useSession()
  if (rawProvider && !provider && !creating) return <Navigate to="/settings/ai-models#providers" replace />
  if (provider === 'omniroute' && !capabilities.omniroute) {
    return <Navigate to="/settings/ai-models#providers" replace />
  }
  return (
    <SettingsShell
      badges={badges}
      drawer={
        creating ? (
          <NewCustomProvider
            client={client}
            onSaved={(created, catalogOk) =>
              navigate(`/settings/providers/${created}`, { replace: true, state: { catalogUnavailable: !catalogOk } })
            }
            onClose={() => navigate('/settings/ai-models#providers')}
          />
        ) : provider ? (
          <ProviderDetail
            key={provider}
            provider={provider}
            client={client}
            catalogUnavailable={(location.state as { catalogUnavailable?: boolean } | null)?.catalogUnavailable === true}
            onClose={() =>
              navigate('/settings/ai-models#providers', { state: { focusProvider: provider } })
            }
          />
        ) : undefined
      }
    >
      <ProvidersSection client={client} />
    </SettingsShell>
  )
}
