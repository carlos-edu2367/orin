import { useEffect, useRef, type FormEvent, type RefObject } from 'react'
import type { Project } from '../../../api/projects'
import { useTheme } from '../../../app/ThemeContext'
import type { ResolvedExperienceMode } from '../../../app/UserPreferencesContext'
import { useI18n } from '../../../i18n'
import type { ContextUsage } from '../activityTypes'
import { ContextIndicator } from '../ContextIndicator'
import type { ChatHeaderMode } from './ChatHeaderLeft'
import { isKeyboardCaptureEvent } from '../../keybindings/keyboardCapture'

export type ChatHeaderOverflowMenuProps = {
  open: boolean
  onClose: () => void
  triggerRef: RefObject<HTMLButtonElement | null>
  conversationMode: ChatHeaderMode
  resolvedExperienceMode: ResolvedExperienceMode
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
  pulseStudioOpen?: boolean
  onOpenPulseStudio?: () => void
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

export function ChatHeaderOverflowMenu({
  open,
  onClose,
  triggerRef,
  conversationMode,
  resolvedExperienceMode,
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
  pulseStudioOpen,
  onOpenPulseStudio,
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
  hasScheduledOrigin = false,
}: ChatHeaderOverflowMenuProps) {
  const { t } = useI18n()
  const { chatWidth, setChatWidth, chatToolContrast, setChatToolContrast, setUserMessageStyle } =
    useTheme()
  const chatStretched = chatWidth !== 'compact'
  const chatCards = chatToolContrast === 'enhanced'
  const selectChatStyle = (cards: boolean) => {
    // "Cards" is the 1.4.5 comfort look (tool cards + full-width user strip); "Classic" the original.
    setChatToolContrast(cards ? 'enhanced' : 'standard')
    setUserMessageStyle(cards ? 'bar' : 'bubble')
  }
  const menuRef = useRef<HTMLDivElement>(null)
  const isCodeMode = conversationMode === 'code'
  const isPulseMode = conversationMode === 'friend' || conversationMode === 'pulse'
  const showDeveloperTools = isCodeMode || resolvedExperienceMode === 'developer'

  useEffect(() => {
    if (!open) return

    const onKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key === 'Escape') {
        event.preventDefault()
        event.stopPropagation()
        onClose()
        triggerRef.current?.focus()
      }
    }

    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null
      if (!target) return
      if (menuRef.current?.contains(target)) return
      if (triggerRef.current?.contains(target)) return
      onClose()
    }

    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('pointerdown', onPointerDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('pointerdown', onPointerDown)
    }
  }, [onClose, open, triggerRef])

  if (!open) return null

  return (
    <div
      ref={menuRef}
      role="menu"
      aria-label={t('header.overflow.menuLabel')}
      data-testid="chat-header-overflow-menu"
      className="orin-glass-popover chat-header-overflow"
    >
      <div className="chat-header-overflow__section">
        <p className="chat-header-overflow__heading">{t('header.overflow.sectionSession')}</p>

        <div className="chat__project-control" data-testid="conversation-project-control">
          <button
            type="button"
            role="menuitem"
            className={`chat-header-overflow__item${projectMenuOpen ? ' is-active' : ''}`}
            aria-expanded={projectMenuOpen}
            aria-label={t('header.overflow.moveToProject')}
            data-testid="conversation-project-trigger"
            onClick={onToggleProjectMenu}
          >
            <svg
              className="chat__action-icon"
              width="14"
              height="14"
              viewBox="0 0 16 16"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
              aria-hidden="true"
            >
              <path
                d="M2 4.5A1.5 1.5 0 0 1 3.5 3h2.88a1.5 1.5 0 0 1 1.06.44l.87.87a.5.5 0 0 0 .35.15h3.84A1.5 1.5 0 0 1 14 5.96v5.54A1.5 1.5 0 0 1 12.5 13h-9A1.5 1.5 0 0 1 2 11.5v-7Z"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <path d="M8 6.75v3.5M6.25 8.5h3.5" strokeLinecap="round" />
            </svg>
            <span className="chat__action-label">{t('header.overflow.moveToProject')}</span>
            {activeConvProjectName && (
              <span className="chat-header-overflow__item-meta">{activeConvProjectName}</span>
            )}
          </button>

          {projectMenuOpen && (
            <div
              role="dialog"
              aria-label={t('header.overflow.moveToProject')}
              data-testid="conversation-project-menu"
              className="chat-header-overflow__project-panel"
            >
              {(workspacePath || hasScheduledOrigin) && (
                <div className="chat__session-popover-meta">
                  {workspacePath && (
                    <p className="chat__session-popover-path" title={workspacePath}>
                      <code>{workspaceFolderName ?? workspacePath}</code>
                    </p>
                  )}
                  {hasScheduledOrigin && (
                    <p className="chat__session-popover-path">{t('common.nav.schedules')}</p>
                  )}
                </div>
              )}

              <div className="chat-header-overflow__project-list">
                {availableProjects.map((proj) => (
                  <button
                    key={proj.project_id}
                    type="button"
                    className="ghost-button"
                    disabled={projectBusy || proj.project_id === activeConvProjectId}
                    onClick={() => {
                      onMoveToProject(proj.project_id)
                      onClose()
                    }}
                  >
                    {proj.name}
                  </button>
                ))}
                {activeConvProjectId && (
                  <button
                    type="button"
                    className="ghost-button"
                    disabled={projectBusy}
                    data-testid="remove-from-project-button"
                    onClick={() => {
                      onMoveToProject(null)
                      onClose()
                    }}
                  >
                    {t('header.overflow.removeFromProject')}
                  </button>
                )}
              </div>

              <hr className="orin-glass-divider" />

              <form
                onSubmit={(event) => {
                  onCreateProjectFromSession(event)
                }}
                aria-label={t('header.overflow.createProjectTitle')}
                data-testid="create-project-from-session-form"
                className="chat-header-overflow__project-form"
              >
                <p className="chat-header-overflow__heading">
                  {t('header.overflow.createProjectTitle')}
                </p>
                <input
                  type="text"
                  name="project-name"
                  className="chat-header-overflow__project-input"
                  value={newProjectName}
                  onChange={(event) => onNewProjectNameChange(event.target.value)}
                  placeholder={t('header.overflow.projectNamePlaceholder')}
                  aria-label={t('header.overflow.projectNamePlaceholder')}
                />
                <input
                  type="text"
                  name="project-description"
                  className="chat-header-overflow__project-input"
                  value={newProjectDescription}
                  onChange={(event) => onNewProjectDescriptionChange(event.target.value)}
                  placeholder={t('header.overflow.projectDescriptionPlaceholder')}
                  aria-label={t('header.overflow.projectDescriptionPlaceholder')}
                />
                <button
                  type="submit"
                  className="orin-glass-button orin-glass-button--primary"
                  disabled={projectBusy || !newProjectName.trim()}
                >
                  {t('header.overflow.createAndLinkProject')}
                </button>
              </form>
            </div>
          )}
        </div>

        <button
          type="button"
          role="menuitem"
          className={`chat-header-overflow__item${liveVoiceSettingsOpen ? ' is-active' : ''}`}
          aria-pressed={liveVoiceSettingsOpen}
          aria-label={t('settings.pulseVoice.audioDeviceTitle')}
          title={t('settings.pulseVoice.audioDeviceTitle')}
          data-testid="open-live-voice-settings-button"
          onClick={() => {
            onToggleLiveVoiceSettings()
            onClose()
          }}
        >
          <svg
            className="chat__action-icon"
            width="14"
            height="14"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.8"
            strokeLinecap="round"
            aria-hidden="true"
          >
            <rect x="9" y="3" width="6" height="12" rx="3" />
            <path d="M5 11a7 7 0 0 0 14 0M12 18v3" />
          </svg>
          <span className="chat__action-label">{t('settings.pulseVoice.audioDeviceTitle')}</span>
        </button>

        <button
          type="button"
          role="menuitem"
          className={`chat-header-overflow__item${showOverview ? ' is-active' : ''}`}
          aria-pressed={showOverview}
          aria-label={t('header.overflow.overview')}
          title={t('header.overflow.overview')}
          data-testid="conversation-overview-button"
          onClick={() => {
            onToggleOverview()
            onClose()
          }}
        >
          <svg
            className="chat__action-icon"
            width="14"
            height="14"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            aria-hidden="true"
          >
            <circle cx="8" cy="8" r="5.5" />
            <circle cx="8" cy="8" r="2" />
          </svg>
          <span className="chat__action-label">{t('header.overflow.overviewShort')}</span>
        </button>

        {isPulseMode && (
          <button
            type="button"
            role="menuitem"
            className={`chat-header-overflow__item${(pulseStudioOpen ?? friendSoulOpen) ? ' is-active' : ''}`}
            aria-pressed={pulseStudioOpen ?? friendSoulOpen}
            aria-label={t('header.overflow.customizePulse')}
            title={t('header.overflow.customizePulse')}
            data-testid="open-pulse-studio-button"
            onClick={() => {
              ;(onOpenPulseStudio ?? onToggleFriendSoul)()
              onClose()
            }}
          >
            <svg
              className="chat__action-icon"
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.8"
              strokeLinecap="round"
              aria-hidden="true"
            >
              <path d="M12 3l1.9 4.6L18.5 9l-4.6 1.9L12 15.5l-1.9-4.6L5.5 9l4.6-1.4z" />
              <path d="M19 15l.8 1.9L21.7 18l-1.9.8L19 20.7l-.8-1.9L16.3 18l1.9-1.1z" />
            </svg>
            <span className="chat__action-label">{t('header.overflow.customizePulse')}</span>
          </button>
        )}

        <div className="chat-header-overflow__view-row">
          <span className="chat-header-overflow__view-label">
            {t('header.overflow.viewSwitchLabel')}
          </span>
          <div
            role="group"
            aria-label={t('header.overflow.viewSwitchLabel')}
            data-testid="chat-view-switch"
            className="chat__view-switch"
          >
            <button
              type="button"
              className={!sceneOpen ? 'chat__team-toggle-btn is-active' : 'chat__team-toggle-btn'}
              data-testid="chat-view-chat"
              aria-pressed={!sceneOpen}
              onClick={() => {
                onSelectChatView()
                onClose()
              }}
            >
              <span>{t('header.modeSwitch.chat')}</span>
            </button>
            <button
              type="button"
              className={sceneOpen ? 'chat__team-toggle-btn is-active' : 'chat__team-toggle-btn'}
              data-testid="chat-view-scene"
              aria-pressed={sceneOpen}
              onClick={() => {
                onSelectSceneView()
                onClose()
              }}
            >
              <span>{t('header.overflow.scene')}</span>
            </button>
          </div>
        </div>

        {/* The Pulse chat always keeps a centered column, so the layout switch only applies elsewhere. */}
        {!isPulseMode && (
          <div className="chat-header-overflow__view-row">
            <span className="chat-header-overflow__view-label">
              {t('header.overflow.chatLayoutLabel')}
            </span>
            <div
              role="group"
              aria-label={t('header.overflow.chatLayoutLabel')}
              data-testid="chat-layout-switch"
              className="chat__view-switch"
            >
              <button
                type="button"
                className={!chatStretched ? 'chat__team-toggle-btn is-active' : 'chat__team-toggle-btn'}
                data-testid="chat-layout-compact"
                aria-pressed={!chatStretched}
                onClick={() => setChatWidth('compact')}
              >
                <span>{t('header.overflow.chatLayoutCompact')}</span>
              </button>
              <button
                type="button"
                className={chatStretched ? 'chat__team-toggle-btn is-active' : 'chat__team-toggle-btn'}
                data-testid="chat-layout-stretched"
                aria-pressed={chatStretched}
                onClick={() => setChatWidth('full')}
              >
                <span>{t('header.overflow.chatLayoutStretched')}</span>
              </button>
            </div>
          </div>
        )}

        <div className="chat-header-overflow__view-row">
          <span className="chat-header-overflow__view-label">
            {t('header.overflow.chatStyleLabel')}
          </span>
          <div
            role="group"
            aria-label={t('header.overflow.chatStyleLabel')}
            data-testid="chat-style-switch"
            className="chat__view-switch"
          >
            <button
              type="button"
              className={!chatCards ? 'chat__team-toggle-btn is-active' : 'chat__team-toggle-btn'}
              data-testid="chat-style-classic"
              aria-pressed={!chatCards}
              onClick={() => selectChatStyle(false)}
            >
              <span>{t('header.overflow.chatStyleClassic')}</span>
            </button>
            <button
              type="button"
              className={chatCards ? 'chat__team-toggle-btn is-active' : 'chat__team-toggle-btn'}
              data-testid="chat-style-cards"
              aria-pressed={chatCards}
              onClick={() => selectChatStyle(true)}
            >
              <span>{t('header.overflow.chatStyleCards')}</span>
            </button>
          </div>
        </div>

        {!isCodeMode && (
          <button
            type="button"
            role="menuitem"
            className="chat-header-overflow__item"
            data-testid="chat-open-in-code-button"
            onClick={() => {
              onOpenInCode()
              onClose()
            }}
          >
            <span className="chat__action-icon" aria-hidden="true">
              {'>_'}
            </span>
            <span className="chat__action-label">{t('header.overflow.openInCode')}</span>
          </button>
        )}
      </div>

      {showDeveloperTools && (
        <>
          <hr className="orin-glass-divider" />
          <div className="chat-header-overflow__section" data-testid="overflow-developer-section">
            <p className="chat-header-overflow__heading">{t('header.overflow.sectionWorkspace')}</p>

            {isCodeMode && (
              <button
                type="button"
                role="menuitem"
                className="chat-header-overflow__item"
                data-testid="code-open-history-button"
                onClick={() => {
                  onOpenHistory()
                  onClose()
                }}
              >
                <svg
                  className="chat__action-icon"
                  width="14"
                  height="14"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  aria-hidden="true"
                >
                  <circle cx="8" cy="8" r="5.5" />
                  <path d="M8 5v3.2l2.1 1.4" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
                <span className="chat__action-label">{t('header.overflow.openHistory')}</span>
              </button>
            )}

            {isCodeMode && (
              <button
                type="button"
                role="menuitem"
                className={`chat-header-overflow__item${workspaceDrawerOpen ? ' is-active' : ''}`}
                aria-pressed={workspaceDrawerOpen}
                aria-label={t('header.overflow.filesDrawer')}
                title={t('header.overflow.filesDrawer')}
                data-testid="workspace-files-drawer-toggle"
                onClick={() => {
                  onToggleWorkspaceDrawer()
                  onClose()
                }}
              >
                <svg
                  className="chat__action-icon"
                  width="14"
                  height="14"
                  viewBox="0 0 16 16"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.5"
                  aria-hidden="true"
                >
                  <path d="M2 3.5A1.5 1.5 0 0 1 3.5 2h3.172a1.5 1.5 0 0 1 1.06.44l.829.828a.5.5 0 0 0 .353.147H12.5A1.5 1.5 0 0 1 14 4.915v7.585A1.5 1.5 0 0 1 12.5 14h-9A1.5 1.5 0 0 1 2 12.5v-9Z" />
                </svg>
                <span className="chat__action-label">{t('header.overflow.filesDrawer')}</span>
              </button>
            )}

            <div
              className="chat-header-overflow__context-wrap"
              data-testid="overflow-context-indicator"
            >
              <ContextIndicator usage={contextUsage} />
            </div>
          </div>
        </>
      )}
    </div>
  )
}
