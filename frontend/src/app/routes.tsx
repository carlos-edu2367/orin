import type { ReactNode } from 'react'
import { Navigate, useNavigate, useParams } from 'react-router-dom'
import { useMemo } from 'react'
import { createBrowserApiClient } from '../api/client'
import { collaborationFixtureEvents, fixtureExecutions } from '../features/executions/fixtures'
import { ExecutionPage } from '../features/executions/ExecutionPage'
import { ExecutionRoute } from '../features/executions/ExecutionRoute'
import { PipelinesPage } from '../features/pipelines/PipelinesPage'
import { PipelineRunPage } from '../features/pipelines/PipelineRunView'
import { ProvidersSection } from '../features/providers/ProvidersSection'
import { ProviderDetail } from '../features/providers/ProviderDetail'
import { MediaModelsSetting } from '../features/providers/MediaModelsSetting'
import { VisionModelSetting } from '../features/providers/VisionModelSetting'
import { PROVIDER_NAMES, type ProviderName } from '../api/providers'
import { Home } from './Home'
import { ChatPage } from '../features/conversations/ChatPage'
import { SkillsSection } from '../features/skills/SkillsSection'
import { ProjectPage } from '../features/projects/ProjectPage'
import { ProjectsGalleryPage } from '../features/projects/ProjectsGalleryPage'
import { RuntimeSettingsPage } from '../features/settings/RuntimeSettingsPage'
import { SettingsShell } from '../features/settings/SettingsShell'
import { SettingsSection } from '../features/settings/SettingsSection'
import { useSettingsBadges } from '../features/settings/useSettingsBadges'
import { AboutSection } from '../features/settings/AboutSection'
import { BackgroundSection } from '../features/settings/BackgroundSection'
import { BrowserSection } from '../features/settings/BrowserSection'
import { WebSearchSection } from '../features/settings/WebSearchSection'
import { CharactersSection } from '../features/settings/CharactersSection'
import { QuotaAndEffortSection } from '../features/settings/QuotaAndEffortSection'
import { OrchestrationSection } from '../features/settings/OrchestrationSection'
import { VoiceSettingsSection } from '../features/settings/VoiceSettingsSection'
import { WorkspaceSection } from '../features/settings/WorkspaceSection'
import { MemoryPage } from '../features/memory/MemoryPage'
import { SchedulesPage } from '../features/schedules/SchedulesPage'
import { McpSection } from '../features/mcp/McpSection'
import { PluginsSection } from '../features/plugins/PluginsSection'
import { UsersSection } from '../features/users/UsersSection'
import { LibraryHubPage } from '../features/settings/LibraryHubPage'
import { IntegrationsHubPage } from '../features/settings/IntegrationsHubPage'
import { WorkspaceShell } from './WorkspaceShell'
import { AgentsSection } from '../features/codeSettings/AgentsSection'
import { HooksSection } from '../features/codeSettings/HooksSection'
import { KeybindingsSection } from '../features/codeSettings/KeybindingsSection'
import { McpScopesSection } from '../features/codeSettings/McpScopesSection'
import { OutputStylesSection } from '../features/codeSettings/OutputStylesSection'
import { PermissionsSection } from '../features/codeSettings/PermissionsSection'
import { TrustedFoldersSection } from '../features/codeSettings/TrustedFoldersSection'
import { OnboardingWizard } from '../features/onboarding/OnboardingWizard'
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
  // Standalone routes outside WorkspaceShell (onboarding, settings shell, legacy redirects, execution fixtures)
  { path: '/onboarding', element: <OnboardingWizard /> },
  { path: '/settings', element: <Navigate to="/settings/general" replace /> },
  { path: '/settings/general', element: <SettingsRoute><RuntimeSettingsPage embedded /></SettingsRoute> },
  { path: '/settings/characters', element: <SettingsRoute><CharactersSection /></SettingsRoute> },
  { path: '/settings/memory', element: <SettingsRoute><MemoryPage embedded /></SettingsRoute> },
  { path: '/settings/providers', element: <ProviderSettingsRoute /> },
  { path: '/settings/providers/:provider', element: <ProviderSettingsRoute /> },
  { path: '/settings/omniroute', element: <Navigate to="/settings/providers/omniroute" replace /> },
  { path: '/settings/skills', element: <SettingsRoute><SkillsSection /></SettingsRoute> },
  { path: '/settings/skills/:skillId', element: <SettingsRoute><SkillsSection /></SettingsRoute> },
  { path: '/settings/vision', element: <VisionSettingsRoute /> },
  { path: '/settings/media', element: <MediaSettingsRoute /> },
  { path: '/settings/quota-effort', element: <SettingsRoute><QuotaAndEffortSection /></SettingsRoute> },
  { path: '/settings/orchestration', element: <SettingsRoute><OrchestrationSection /></SettingsRoute> },
  { path: '/settings/mcp', element: <SettingsRoute><McpSection /></SettingsRoute> },
  { path: '/settings/web-search', element: <SettingsRoute><WebSearchSection /></SettingsRoute> },
  { path: '/settings/plugins', element: <SettingsRoute><PluginsSection /></SettingsRoute> },
  { path: '/settings/voice', element: <SettingsRoute><VoiceSettingsSection /></SettingsRoute> },
  { path: '/settings/security', element: <SettingsRoute><PermissionsSection /></SettingsRoute> },
  { path: '/settings/permissions', element: <SettingsRoute><PermissionsSection /></SettingsRoute> },
  { path: '/settings/hooks', element: <SettingsRoute><HooksSection /></SettingsRoute> },
  { path: '/settings/mcp-scopes', element: <SettingsRoute><McpScopesSection /></SettingsRoute> },
  { path: '/settings/agents', element: <SettingsRoute><AgentsSection /></SettingsRoute> },
  { path: '/settings/output-styles', element: <SettingsRoute><OutputStylesSection /></SettingsRoute> },
  { path: '/settings/keybindings', element: <SettingsRoute><KeybindingsSection /></SettingsRoute> },
  { path: '/settings/trusted-folders', element: <SettingsRoute><TrustedFoldersSection /></SettingsRoute> },
  { path: '/settings/workspace', element: <SettingsRoute><WorkspaceSection /></SettingsRoute> },
  { path: '/settings/background', element: <SettingsRoute><BackgroundSection /></SettingsRoute> },
  { path: '/settings/browser', element: <SettingsRoute><BrowserSection /></SettingsRoute> },
  { path: '/settings/schedules', element: <SettingsRoute><SchedulesPage embedded /></SettingsRoute> },
  { path: '/settings/about', element: <SettingsRoute><AboutSection /></SettingsRoute> },
  { path: '/settings/users', element: <AdminSettingsRoute><UsersSection /></AdminSettingsRoute> },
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

function SettingsRoute({ children }: { children: ReactNode }) {
  const badges = useSettingsBadges()
  return <SettingsShell badges={badges}>{children}</SettingsShell>
}

function AdminSettingsRoute({ children }: { children: ReactNode }) {
  const session = useSession()
  if (!session.isAdmin || !session.capabilities.user_admin) return <Navigate to="/settings/general" replace />
  return <SettingsRoute>{children}</SettingsRoute>
}

function ProviderSettingsRoute() {
  const { provider: rawProvider } = useParams()
  const navigate = useNavigate()
  const client = useMemo(() => createBrowserApiClient(), [])
  const provider = PROVIDER_NAMES.includes(rawProvider as ProviderName) ? rawProvider as ProviderName : null
  const badges = useSettingsBadges()
  const { capabilities } = useSession()
  if (rawProvider && !provider) return <Navigate to="/settings/providers" replace />
  if (provider === 'omniroute' && !capabilities.omniroute) return <Navigate to="/settings/providers" replace />
  return <SettingsShell badges={badges} drawer={provider ? <ProviderDetail provider={provider} client={client} onClose={() => navigate('/settings/providers')} /> : undefined}><ProvidersSection client={client} /></SettingsShell>
}

function VisionSettingsRoute() {
  return <SettingsRoute><SettingsSection eyebrow="INTELIGÊNCIA / LEITURA VISUAL"><VisionModelSettingRouteContent /></SettingsSection></SettingsRoute>
}

function VisionModelSettingRouteContent() {
  const client = useMemo(() => createBrowserApiClient(), [])
  return <VisionModelSetting client={client} />
}

function MediaSettingsRoute() {
  return <SettingsRoute><SettingsSection eyebrow="INTELIGÊNCIA / GERAÇÃO DE MÍDIA"><MediaModelsSettingRouteContent /></SettingsSection></SettingsRoute>
}

function MediaModelsSettingRouteContent() {
  const client = useMemo(() => createBrowserApiClient(), [])
  return <MediaModelsSetting client={client} />
}
