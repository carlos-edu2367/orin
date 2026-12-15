import { useCallback, useRef, useState, type FormEvent } from 'react'
import type { Project } from '../../../api/projects'
import { useUserPreferences, type ResolvedExperienceMode } from '../../../app/UserPreferencesContext'
import { useI18n } from '../../../i18n'
import type { ContextUsage } from '../activityTypes'
import type { ChatHeaderMode } from './ChatHeaderLeft'
import { ChatHeaderOverflowMenu } from './ChatHeaderOverflowMenu'

export type ChatHeaderRightProps = {
  conversationMode: ChatHeaderMode
  experienceModeOverride?: ResolvedExperienceMode
  liveVoiceOpen: boolean
  onToggleLiveVoice: () => void
  onSelectChatMode: () => void
  workbenchOpen: boolean
  workbenchFileCount: number
  onToggleWorkbench: () => void
  contextUsage: ContextUsage | null
  sceneOpen: boolean
  onSelectChatView: () => void
  onSelectSceneView: () => void
  showOverview: boolean
  onToggleOverview: () => void
  onOpenInCode: () => void
  onOpenHistory: () => void
  workspaceDrawerOpen: boolean
  onToggleWorkspaceDrawer: () => void
  friendSoulOpen: boolean
  onToggleFriendSoul: () => void
  liveVoiceSettingsOpen: boolean
  onToggleLiveVoiceSettings: () => void
  projectMenuOpen: boolean
  onToggleProjectMenu: () => void
  activeConvProjectId?: string | null
  activeConvProjectName?: string | null
  availableProjects: Project[]
  projectBusy: boolean
  onMoveToProject: (projectId: string | null) => void
  newProjectName: string
  onNewProjectNameChange: (value: string) => void
  newProjectDescription: string
  onNewProjectDescriptionChange: (value: string) => void
  onCreateProjectFromSession: (event: FormEvent<HTMLFormElement>) => void
  workspacePath?: string | null
  workspaceFolderName?: string | null
  hasScheduledOrigin?: boolean
}

export function ChatHeaderRight({
  conversationMode,
  experienceModeOverride,
  liveVoiceOpen,
  onToggleLiveVoice,
  onSelectChatMode,
  workbenchOpen,
  workbenchFileCount,
  onToggleWorkbench,
  contextUsage,
  sceneOpen,
  onSelectChatView,
  onSelectSceneView,
  showOverview,
  onToggleOverview,
  onOpenInCode,
  onOpenHistory,
  workspaceDrawerOpen,
  onToggleWorkspaceDrawer,
  friendSoulOpen,
  onToggleFriendSoul,
  liveVoiceSettingsOpen,
  onToggleLiveVoiceSettings,
  projectMenuOpen,
  onToggleProjectMenu,
  activeConvProjectId,
  activeConvProjectName,
  availableProjects,
  projectBusy,
  onMoveToProject,
  newProjectName,
  onNewProjectNameChange,
  newProjectDescription,
  onNewProjectDescriptionChange,
  onCreateProjectFromSession,
  workspacePath,
  workspaceFolderName,
  hasScheduledOrigin,
}: ChatHeaderRightProps) {
  const { t } = useI18n()
  const { resolvedExperienceMode, markDeveloperSignal } = useUserPreferences()
  const [menuOpen, setMenuOpen] = useState(false)
  const triggerRef = useRef<HTMLButtonElement>(null)
  const effectiveExperienceMode = experienceModeOverride ?? resolvedExperienceMode
  const isCodeMode = conversationMode === 'code'
  const isPulseConversation = conversationMode === 'friend' || conversationMode === 'pulse'

  const handleCloseMenu = useCallback(() => {
    setMenuOpen(false)
  }, [])

  const handleOpenInCode = useCallback(() => {
    markDeveloperSignal()
    onOpenInCode()
  }, [markDeveloperSignal, onOpenInCode])

  return (
    <div className="chat-header-right" data-testid="chat-header-right">
      {isCodeMode ? (
        <button
          type="button"
          className={`orin-glass-pill chat-header-workbench-btn${workbenchOpen ? ' is-active' : ''}`}
          data-testid="code-workbench-toggle"
          aria-pressed={workbenchOpen}
          aria-expanded={workbenchOpen}
          aria-label={t('header.workbench.ariaLabel')}
          title={workbenchOpen ? t('header.workbench.close') : t('header.workbench.open')}
          onClick={onToggleWorkbench}
        >
          <svg
            width="14"
            height="14"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            aria-hidden="true"
          >
            <rect x="2" y="2.5" width="12" height="11" rx="2" />
            <path d="M9.5 2.5v11" />
          </svg>
          <span>{t('header.workbench.toggle')}</span>
          {workbenchFileCount > 0 && (
            <span className="chat__workbench-toggle-badge chat-header-workbench-btn__badge">
              {workbenchFileCount}
            </span>
          )}
        </button>
      ) : (
        <div
          role="group"
          className={`orin-glass-pill chat-header-voice-switch${isPulseConversation ? ' chat-header-voice-switch--pulse' : ''}`}
          data-testid="chat-voice-chat-switch"
          aria-label={t('header.modeSwitch.groupLabel')}
        >
          <button
            type="button"
            className={`chat-header-voice-switch__btn chat-header-voice-switch__btn--voice${liveVoiceOpen ? ' is-active' : ''}`}
            data-testid="chat-voice-button"
            aria-pressed={liveVoiceOpen}
            aria-label={t('header.modeSwitch.switchToVoice')}
            title={t('header.modeSwitch.switchToVoice')}
            onClick={onToggleLiveVoice}
          >
            {isPulseConversation ? (
              <svg
                width="13"
                height="13"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M5.2 2.4 6.6 5.2 5.1 6.4a8.2 8.2 0 0 0 4.5 4.5l1.2-1.5 2.8 1.4v2.1a1.3 1.3 0 0 1-1.4 1.3A10.9 10.9 0 0 1 1.8 3.8 1.3 1.3 0 0 1 3.1 2.4h2.1Z" />
              </svg>
            ) : (
              <svg
                width="13"
                height="13"
                viewBox="0 0 16 16"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.6"
                strokeLinecap="round"
                aria-hidden="true"
              >
                <path d="M3 6.5v3M6.3 4v8M9.7 5.2v5.6M13 6.8v2.4" />
              </svg>
            )}
            <span>{t('header.modeSwitch.voice')}</span>
          </button>
          <button
            type="button"
            className={`chat-header-voice-switch__btn${!liveVoiceOpen ? ' is-active' : ''}`}
            data-testid="chat-mode-chat-button"
            aria-pressed={!liveVoiceOpen}
            aria-label={t('header.modeSwitch.switchToChat')}
            title={t('header.modeSwitch.switchToChat')}
            onClick={onSelectChatMode}
          >
            <span>{t('header.modeSwitch.chat')}</span>
          </button>
        </div>
      )}

      {isPulseConversation && (
        <button
          type="button"
          className={`orin-glass-pill chat-header-pulse-settings-btn${friendSoulOpen ? ' is-active' : ''}`}
          data-testid="chat-pulse-settings-button"
          aria-expanded={friendSoulOpen}
          aria-label={t('header.overflow.customizePulse')}
          title={t('header.overflow.customizePulse')}
          onClick={onToggleFriendSoul}
        >
          <svg
            width="15"
            height="15"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
            aria-hidden="true"
          >
            <path d="M2.5 4.2h4" />
            <path d="M10.5 4.2h3" />
            <circle cx="8.5" cy="4.2" r="1.6" />
            <path d="M2.5 8h1.5" />
            <path d="M8 8h5.5" />
            <circle cx="6" cy="8" r="1.6" />
            <path d="M2.5 11.8h6" />
            <path d="M12.5 11.8h1" />
            <circle cx="10.5" cy="11.8" r="1.6" />
          </svg>
        </button>
      )}

      <button
        ref={triggerRef}
        type="button"
        className={`orin-glass-pill chat-header-more-btn${menuOpen ? ' is-active' : ''}`}
        data-testid="chat-header-more-button"
        aria-haspopup="menu"
        aria-expanded={menuOpen}
        aria-label={t('header.overflow.triggerLabel')}
        title={t('header.overflow.triggerLabel')}
        onClick={() => setMenuOpen((prev) => !prev)}
      >
        <svg
          width="16"
          height="16"
          viewBox="0 0 16 16"
          fill="currentColor"
          aria-hidden="true"
        >
          <circle cx="3.2" cy="8" r="1.25" />
          <circle cx="8" cy="8" r="1.25" />
          <circle cx="12.8" cy="8" r="1.25" />
        </svg>
      </button>

      <ChatHeaderOverflowMenu
        open={menuOpen}
        onClose={handleCloseMenu}
        triggerRef={triggerRef}
        conversationMode={conversationMode}
        resolvedExperienceMode={effectiveExperienceMode}
        contextUsage={contextUsage}
        sceneOpen={sceneOpen}
        onSelectChatView={onSelectChatView}
        onSelectSceneView={onSelectSceneView}
        showOverview={showOverview}
        onToggleOverview={onToggleOverview}
        onOpenInCode={handleOpenInCode}
        onOpenHistory={onOpenHistory}
        workspaceDrawerOpen={workspaceDrawerOpen}
        onToggleWorkspaceDrawer={onToggleWorkspaceDrawer}
        friendSoulOpen={friendSoulOpen}
        onToggleFriendSoul={onToggleFriendSoul}
        liveVoiceSettingsOpen={liveVoiceSettingsOpen}
        onToggleLiveVoiceSettings={onToggleLiveVoiceSettings}
        projectMenuOpen={projectMenuOpen}
        onToggleProjectMenu={onToggleProjectMenu}
        activeConvProjectId={activeConvProjectId}
        activeConvProjectName={activeConvProjectName}
        availableProjects={availableProjects}
        projectBusy={projectBusy}
        onMoveToProject={onMoveToProject}
        newProjectName={newProjectName}
        onNewProjectNameChange={onNewProjectNameChange}
        newProjectDescription={newProjectDescription}
        onNewProjectDescriptionChange={onNewProjectDescriptionChange}
        onCreateProjectFromSession={onCreateProjectFromSession}
        workspacePath={workspacePath}
        workspaceFolderName={workspaceFolderName}
        hasScheduledOrigin={hasScheduledOrigin}
      />
    </div>
  )
}
