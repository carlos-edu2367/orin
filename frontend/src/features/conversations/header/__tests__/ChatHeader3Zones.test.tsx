import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter } from 'react-router-dom'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { AUTO_MODEL_ID, AUTO_PROVIDER, PROVIDER_NAMES } from '../../../../api/providers'
import { ThemeProvider } from '../../../../app/ThemeContext'
import {
  DEVELOPER_SIGNAL_STORAGE_KEY,
  EXPERIENCE_MODE_STORAGE_KEY,
  UserPreferencesProvider,
} from '../../../../app/UserPreferencesContext'
import type { PulseAvatarFamily, PulseSemanticState } from '../../../../components/PulseAvatar'
import { I18nProvider } from '../../../../i18n'
import { WorkspaceNavigation } from '../../../projects/WorkspaceNavigation'
import type { ContextUsage } from '../../activityTypes'
import comfortCss from '../../../../styles/comfortUi.css?raw'
import {
  ChatHeaderCenterPill,
  ChatHeaderLeft,
  ChatHeaderRight,
  type ChatHeaderMode,
} from '../index'

function makeContextUsage(percentage: number): ContextUsage {
  return {
    used_tokens: Math.round((percentage / 100) * 128000),
    limit_tokens: 128000,
    percentage,
    system_prompt_tokens: 1200,
    history_tokens: 10000,
    input_tokens: 500,
    tools_tokens: 2000,
    skills_tokens: 300,
    mcps_tokens: 400,
    compaction_enabled: true,
    compaction_count: 0,
    omitted_messages: 0,
    window_source: 'catalog',
    window_detail: undefined,
  }
}

type HeaderHarnessProps = {
  mode?: ChatHeaderMode
  title?: string
  projectId?: string | null
  projectName?: string | null
  pulseName?: string | null
  pulseMascotFamily?: PulseAvatarFamily
  pulseMascotPreset?: string
  pulseAvatarState?: PulseSemanticState
  pulseAvatarLayoutId?: string
  railCollapsed?: boolean
  onExpandRail?: () => void
  liveVoiceOpen?: boolean
  onToggleLiveVoice?: () => void
  onSelectChatMode?: () => void
  workbenchOpen?: boolean
  workbenchFileCount?: number
  onToggleWorkbench?: () => void
  onOpenInCode?: () => void
  onOpenHistory?: () => void
  onToggleWorkspaceDrawer?: () => void
  onToggleFriendSoul?: () => void
  onToggleLiveVoiceSettings?: () => void
  onToggleOverview?: () => void
  onMoveToProject?: (projectId: string | null) => void
  projectMenuOpen?: boolean
  onToggleProjectMenu?: () => void
  contextUsage?: ContextUsage | null
}

function renderThreeZoneHeader(props: HeaderHarnessProps = {}) {
  const mode = props.mode ?? 'chat'
  return render(
    <I18nProvider initialLocale="en">
      <ThemeProvider>
        <UserPreferencesProvider>
          <MemoryRouter>
            <header className="canvas-header canvas-header--glass" data-testid="canvas-header">
              <div className="canvas-header__left">
                <ChatHeaderLeft
                  headerTitle={props.title ?? 'Quarterly Planning'}
                  conversationMode={mode}
                  activeConvProjectId={props.projectId ?? 'proj-1'}
                  activeConvProjectName={props.projectName ?? 'Roadmap'}
                  workspaceFolderName={mode === 'code' ? 'orin-repo' : null}
                  workspacePath={mode === 'code' ? '/repo/orin' : null}
                  railCollapsed={props.railCollapsed}
                  onExpandRail={props.onExpandRail}
                />
              </div>
              <div className="canvas-header__center">
                <ChatHeaderCenterPill
                  conversationMode={mode}
                  pulseName={props.pulseName ?? 'Aria'}
                  pulseMascotFamily={props.pulseMascotFamily}
                  pulseMascotPreset={props.pulseMascotPreset}
                  pulseAvatarState={props.pulseAvatarState}
                  pulseAvatarLayoutId={props.pulseAvatarLayoutId}
                  provider={AUTO_PROVIDER}
                  providers={[...PROVIDER_NAMES]}
                  onProviderChange={vi.fn()}
                  models={[]}
                  modelId={AUTO_MODEL_ID}
                  onModelChange={vi.fn()}
                  onSelectAuto={vi.fn()}
                  sharedPoolReady
                  contextUsage={props.contextUsage ?? null}
                />
              </div>
              <div className="canvas-header__right">
                <ChatHeaderRight
                  conversationMode={mode}
                  liveVoiceOpen={props.liveVoiceOpen ?? false}
                  onToggleLiveVoice={props.onToggleLiveVoice ?? vi.fn()}
                  onSelectChatMode={props.onSelectChatMode ?? vi.fn()}
                  workbenchOpen={props.workbenchOpen ?? false}
                  workbenchFileCount={props.workbenchFileCount ?? 0}
                  onToggleWorkbench={props.onToggleWorkbench ?? vi.fn()}
                  contextUsage={props.contextUsage ?? null}
                  sceneOpen={false}
                  onSelectChatView={vi.fn()}
                  onSelectSceneView={vi.fn()}
                  showOverview={false}
                  onToggleOverview={props.onToggleOverview ?? vi.fn()}
                  onOpenInCode={props.onOpenInCode ?? vi.fn()}
                  onOpenHistory={props.onOpenHistory ?? vi.fn()}
                  workspaceDrawerOpen={false}
                  onToggleWorkspaceDrawer={props.onToggleWorkspaceDrawer ?? vi.fn()}
                  friendSoulOpen={false}
                  onToggleFriendSoul={props.onToggleFriendSoul ?? vi.fn()}
                  liveVoiceSettingsOpen={false}
                  onToggleLiveVoiceSettings={props.onToggleLiveVoiceSettings ?? vi.fn()}
                  projectMenuOpen={props.projectMenuOpen ?? false}
                  onToggleProjectMenu={props.onToggleProjectMenu ?? vi.fn()}
                  activeConvProjectId={props.projectId ?? 'proj-1'}
                  activeConvProjectName={props.projectName ?? 'Roadmap'}
                  availableProjects={[
                    {
                      project_id: 'proj-1',
                      name: 'Roadmap',
                      description: '',
                      workspace_id: 'ws-1',
                      created_at: '2026-10-01T00:00:00Z',
                      updated_at: '2026-10-01T00:00:00Z',
                      archived_at: null,
                    },
                    {
                      project_id: 'proj-2',
                      name: 'Marketing',
                      description: '',
                      workspace_id: 'ws-2',
                      created_at: '2026-10-01T00:00:00Z',
                      updated_at: '2026-10-01T00:00:00Z',
                      archived_at: null,
                    },
                  ]}
                  projectBusy={false}
                  onMoveToProject={props.onMoveToProject ?? vi.fn()}
                  newProjectName=""
                  onNewProjectNameChange={vi.fn()}
                  newProjectDescription=""
                  onNewProjectDescriptionChange={vi.fn()}
                  onCreateProjectFromSession={vi.fn((event) => event.preventDefault())}
                />
              </div>
            </header>
          </MemoryRouter>
        </UserPreferencesProvider>
      </ThemeProvider>
    </I18nProvider>,
  )
}

describe('ChatHeader 3-Zone Liquid Glass redesign', () => {
  beforeEach(() => {
    window.localStorage.clear()
  })

  it('renders 3 clean zones in Chat mode with single h1, Orin Auto pill, [Voice | Chat] switch, and expandable rail button', async () => {
    const user = userEvent.setup()
    const onExpandRail = vi.fn()
    const onToggleLiveVoice = vi.fn()
    const onSelectChatMode = vi.fn()

    renderThreeZoneHeader({
      mode: 'chat',
      railCollapsed: true,
      onExpandRail,
      onToggleLiveVoice,
      onSelectChatMode,
    })

    // Left zone: expand rail button + breadcrumb + single h1, no code badge
    const expandBtn = screen.getByTestId('header-expand-rail-button')
    await user.click(expandBtn)
    expect(onExpandRail).toHaveBeenCalledTimes(1)

    expect(screen.getByTestId('conversation-project-badge')).toHaveTextContent('Roadmap')
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    expect(screen.getByRole('heading', { level: 1, name: 'Quarterly Planning' })).toBeInTheDocument()
    expect(screen.queryByTestId('orin-code-badge')).not.toBeInTheDocument()
    expect(screen.queryByTestId('orin-code-workspace-chip')).not.toBeInTheDocument()

    // Center zone: Orin Auto pill, no context alert below 75%
    const centerPill = screen.getByTestId('chat-header-center-pill')
    expect(centerPill).toHaveClass('orin-glass-pill')
    expect(within(centerPill).getByTestId('model-picker-model-trigger')).toHaveTextContent('Orin Auto')
    expect(screen.queryByTestId('header-context-alert')).not.toBeInTheDocument()

    // Right zone: [Voice | Chat] switch + overflow trigger
    const voiceSwitch = screen.getByTestId('chat-voice-chat-switch')
    const voiceBtn = within(voiceSwitch).getByTestId('chat-voice-button')
    const chatBtn = within(voiceSwitch).getByTestId('chat-mode-chat-button')
    expect(voiceBtn).toHaveTextContent('Voice')
    expect(chatBtn).toHaveTextContent('Chat')
    expect(voiceBtn).toHaveAttribute('aria-pressed', 'false')
    expect(chatBtn).toHaveAttribute('aria-pressed', 'true')

    await user.click(voiceBtn)
    expect(onToggleLiveVoice).toHaveBeenCalledTimes(1)
    await user.click(chatBtn)
    expect(onSelectChatMode).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('code-workbench-toggle')).not.toBeInTheDocument()
  })

  it('renders Pulse · <name> indicator with mini PulseAvatar in center pill and Customize Pulse inside overflow menu for friend/pulse mode', async () => {
    const user = userEvent.setup()
    const onToggleFriendSoul = vi.fn()

    renderThreeZoneHeader({
      mode: 'pulse',
      pulseName: 'Nova',
      pulseMascotFamily: 'mascot',
      pulseMascotPreset: 'orin_glass',
      pulseAvatarState: 'listening',
      pulseAvatarLayoutId: 'pulse-avatar-nova',
      onToggleFriendSoul,
    })

    const pulseIndicator = screen.getByTestId('chat-header-pulse-indicator')
    expect(pulseIndicator).toHaveTextContent('Pulse · Nova')
    const miniAvatar = within(pulseIndicator).getByTestId('chat-header-pulse-avatar')
    expect(miniAvatar).toHaveAttribute('data-pulse-family', 'mascot')
    expect(miniAvatar).toHaveAttribute('data-pulse-preset', 'orin_glass')
    expect(miniAvatar).toHaveAttribute('data-pulse-state', 'listening')
    expect(screen.getByTestId('chat-voice-chat-switch')).toBeInTheDocument()

    await user.click(screen.getByTestId('chat-header-more-button'))
    const studioBtn = screen.getByTestId('open-pulse-studio-button')
    expect(studioBtn).toBeInTheDocument()
    expect(studioBtn).toHaveTextContent('Customize Pulse')
    await user.click(studioBtn)
    expect(onToggleFriendSoul).toHaveBeenCalledTimes(1)
  })

  it('renders Code mode with >_ badge, visually-hidden workspace chip, Workbench pill counter, and developer overflow items', async () => {
    const user = userEvent.setup()
    const onToggleWorkbench = vi.fn()
    const onOpenHistory = vi.fn()
    const onToggleWorkspaceDrawer = vi.fn()

    renderThreeZoneHeader({
      mode: 'code',
      workbenchOpen: false,
      workbenchFileCount: 3,
      onToggleWorkbench,
      onOpenHistory,
      onToggleWorkspaceDrawer,
      contextUsage: makeContextUsage(45),
    })

    expect(screen.getByTestId('orin-code-badge')).toHaveTextContent('>_ Orin Code')
    expect(screen.getByTestId('orin-code-workspace-chip')).toHaveTextContent('orin-repo')
    expect(screen.queryByTestId('chat-voice-chat-switch')).not.toBeInTheDocument()
    expect(screen.queryByTestId('header-context-alert')).not.toBeInTheDocument()

    const wbBtn = screen.getByTestId('code-workbench-toggle')
    expect(wbBtn).toHaveTextContent('Workbench')
    expect(wbBtn).toHaveTextContent('3')
    await user.click(wbBtn)
    expect(onToggleWorkbench).toHaveBeenCalledTimes(1)

    await user.click(screen.getByTestId('chat-header-more-button'))
    expect(screen.getByTestId('code-open-history-button')).toHaveTextContent('Session history')
    expect(screen.getByTestId('workspace-files-drawer-toggle')).toHaveTextContent('Workspace files')
    expect(screen.getByTestId('overflow-context-indicator')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-open-in-code-button')).not.toBeInTheDocument()

    await user.click(screen.getByTestId('code-open-history-button'))
    expect(onOpenHistory).toHaveBeenCalledTimes(1)
    expect(screen.queryByTestId('chat-header-overflow-menu')).not.toBeInTheDocument()
  })

  it('closes overflow menu on Escape restoring focus to trigger, and preserves project controls inside menu', async () => {
    const user = userEvent.setup()
    const onMoveToProject = vi.fn()

    renderThreeZoneHeader({
      mode: 'chat',
      projectMenuOpen: true,
      onMoveToProject,
    })

    const moreBtn = screen.getByTestId('chat-header-more-button')
    expect(moreBtn).toHaveAttribute('aria-expanded', 'false')

    await user.click(moreBtn)
    expect(moreBtn).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByTestId('chat-header-overflow-menu')).toBeInTheDocument()
    expect(screen.getByTestId('conversation-project-control')).toBeInTheDocument()
    expect(screen.getByTestId('conversation-project-trigger')).toHaveTextContent('Move to project')
    expect(screen.getByTestId('remove-from-project-button')).toHaveTextContent('Remove from project')

    const form = screen.getByTestId('create-project-from-session-form')
    expect(within(form).getByText('Create project from session')).toBeInTheDocument()
    expect(within(form).getByPlaceholderText('New project name')).toBeInTheDocument()
    expect(within(form).getByPlaceholderText('Description (optional)')).toBeInTheDocument()
    expect(within(form).getByRole('button', { name: 'Create project and link' })).toBeInTheDocument()

    const overviewBtn = screen.getByTestId('conversation-overview-button')
    expect(overviewBtn).toHaveTextContent('Overview')
    expect(overviewBtn).toHaveAttribute('aria-label', 'Conversation overview')
    expect(overviewBtn).toHaveAttribute('title', 'Conversation overview')

    expect(screen.getByTestId('chat-view-switch')).toHaveAttribute('aria-label', 'Conversation view')
    expect(screen.getByTestId('chat-view-scene')).toHaveTextContent('Scene')

    await user.keyboard('{Escape}')
    expect(screen.queryByTestId('chat-header-overflow-menu')).not.toBeInTheDocument()
    expect(moreBtn).toHaveAttribute('aria-expanded', 'false')
    expect(document.activeElement).toBe(moreBtn)

    // Clicking Scene closes the overflow popover over the scene view
    await user.click(moreBtn)
    expect(screen.getByTestId('chat-header-overflow-menu')).toBeInTheDocument()
    await user.click(screen.getByTestId('chat-view-scene'))
    expect(screen.queryByTestId('chat-header-overflow-menu')).not.toBeInTheDocument()
  })

  it('shows context micro-arc alert only at >= 75% (warn) and >= 90% (danger)', () => {
    const { rerender } = renderThreeZoneHeader({ contextUsage: makeContextUsage(74) })
    expect(screen.queryByTestId('header-context-alert')).not.toBeInTheDocument()

    rerender(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesProvider>
            <MemoryRouter>
              <ChatHeaderCenterPill
                conversationMode="chat"
                provider={AUTO_PROVIDER}
                providers={[...PROVIDER_NAMES]}
                onProviderChange={vi.fn()}
                models={[]}
                modelId={AUTO_MODEL_ID}
                onModelChange={vi.fn()}
                contextUsage={makeContextUsage(78)}
              />
            </MemoryRouter>
          </UserPreferencesProvider>
        </ThemeProvider>
      </I18nProvider>,
    )
    const warnAlert = screen.getByTestId('header-context-alert')
    expect(warnAlert).toHaveAttribute('data-tone', 'warn')
    expect(warnAlert).toHaveTextContent('78%')

    rerender(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesProvider>
            <MemoryRouter>
              <ChatHeaderCenterPill
                conversationMode="chat"
                provider={AUTO_PROVIDER}
                providers={[...PROVIDER_NAMES]}
                onProviderChange={vi.fn()}
                models={[]}
                modelId={AUTO_MODEL_ID}
                onModelChange={vi.fn()}
                contextUsage={makeContextUsage(93)}
              />
            </MemoryRouter>
          </UserPreferencesProvider>
        </ThemeProvider>
      </I18nProvider>,
    )
    const dangerAlert = screen.getByTestId('header-context-alert')
    expect(dangerAlert).toHaveAttribute('data-tone', 'danger')
    expect(dangerAlert).toHaveTextContent('93%')
  })

  it('adapts between Standard Mode and Developer Mode, and marks developer signal when clicking Open in Orin Code', async () => {
    const user = userEvent.setup()
    const onOpenInCode = vi.fn()

    // Standard mode: developer section hidden, Open in Orin Code available and triggers devSignal
    renderThreeZoneHeader({ mode: 'chat', onOpenInCode })
    await user.click(screen.getByTestId('chat-header-more-button'))
    expect(screen.queryByTestId('overflow-developer-section')).not.toBeInTheDocument()

    const openCodeBtn = screen.getByTestId('chat-open-in-code-button')
    await user.click(openCodeBtn)
    expect(onOpenInCode).toHaveBeenCalledTimes(1)
    expect(window.localStorage.getItem(DEVELOPER_SIGNAL_STORAGE_KEY)).toBe('true')

    // Reopen menu: now resolvedExperienceMode === 'developer', so developer section is visible
    await user.click(screen.getByTestId('chat-header-more-button'))
    expect(screen.getByTestId('overflow-developer-section')).toBeInTheDocument()
    expect(screen.getByTestId('overflow-context-indicator')).toBeInTheDocument()
  })

  it('keeps sidebar-new-code visually hidden in Standard Mode and surfaces it in Developer Mode', () => {
    window.localStorage.setItem(EXPERIENCE_MODE_STORAGE_KEY, 'standard')
    const { unmount } = render(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesProvider>
            <MemoryRouter>
              <WorkspaceNavigation />
            </MemoryRouter>
          </UserPreferencesProvider>
        </ThemeProvider>
      </I18nProvider>,
    )
    expect(screen.getByTestId('sidebar-new-code')).toHaveClass('visually-hidden')
    unmount()

    window.localStorage.setItem(EXPERIENCE_MODE_STORAGE_KEY, 'developer')
    render(
      <I18nProvider initialLocale="en">
        <ThemeProvider>
          <UserPreferencesProvider>
            <MemoryRouter>
              <WorkspaceNavigation />
            </MemoryRouter>
          </UserPreferencesProvider>
        </ThemeProvider>
      </I18nProvider>,
    )
    const devCodeBtn = screen.getByTestId('sidebar-new-code')
    expect(devCodeBtn).not.toHaveClass('visually-hidden')
    expect(devCodeBtn).toHaveClass('orin-glass-pill')
    expect(devCodeBtn).toHaveTextContent('Orin Code')
  })

  it('switches chat layout (compact default / stretched) and chat style (classic default / cards) from the overflow menu', async () => {
    const user = userEvent.setup()
    renderThreeZoneHeader({ mode: 'chat' })
    const root = document.documentElement
    expect(root.getAttribute('data-chat-width')).toBe('compact')
    expect(root.getAttribute('data-chat-contrast')).toBe('standard')
    expect(root.getAttribute('data-user-message-style')).toBe('bubble')

    await user.click(screen.getByTestId('chat-header-more-button'))
    expect(screen.getByTestId('chat-layout-compact')).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByTestId('chat-style-classic')).toHaveAttribute('aria-pressed', 'true')

    await user.click(screen.getByTestId('chat-layout-stretched'))
    expect(root.getAttribute('data-chat-width')).toBe('full')
    expect(window.localStorage.getItem('orin.theme.chatWidth')).toBe('full')
    expect(screen.getByTestId('chat-layout-stretched')).toHaveAttribute('aria-pressed', 'true')

    await user.click(screen.getByTestId('chat-style-cards'))
    expect(root.getAttribute('data-chat-contrast')).toBe('enhanced')
    expect(root.getAttribute('data-user-message-style')).toBe('bar')
    expect(screen.getByTestId('chat-style-cards')).toHaveAttribute('aria-pressed', 'true')

    await user.click(screen.getByTestId('chat-layout-compact'))
    await user.click(screen.getByTestId('chat-style-classic'))
    expect(root.getAttribute('data-chat-width')).toBe('compact')
    expect(root.getAttribute('data-chat-contrast')).toBe('standard')
    expect(root.getAttribute('data-user-message-style')).toBe('bubble')
  })

  it('hides the layout switch in the Pulse chat, which always keeps a centered column', async () => {
    const user = userEvent.setup()
    renderThreeZoneHeader({ mode: 'pulse' })
    await user.click(screen.getByTestId('chat-header-more-button'))
    expect(screen.queryByTestId('chat-layout-switch')).not.toBeInTheDocument()
    expect(screen.getByTestId('chat-style-switch')).toBeInTheDocument()
    // The wide/full width overrides must never target the Pulse reading column (the
    // `.chat__thread > *` overflow guard only caps children and is fine everywhere).
    const widthRules = comfortCss.split('/* ---------- 2.')[0]
    for (const selector of widthRules.match(/html\[data-chat-width="(?:full|wide)"\][^,{]*\.chat__thread(?! >)/g) ?? []) {
      expect(selector).toContain(':not(.chat--pulse-friendly)')
    }
    expect(widthRules).not.toMatch(/html\[data-chat-width="(?:full|wide)"\] \.chat--pulse-friendly/)
  })
})
