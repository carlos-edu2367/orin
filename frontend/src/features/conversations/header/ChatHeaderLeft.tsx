import { Link } from 'react-router-dom'
import type { ConversationMode } from '../../../api/conversations'
import { useI18n } from '../../../i18n'

export type ChatHeaderMode = ConversationMode | 'pulse'

export type ChatHeaderLeftProps = {
  headerTitle: string
  conversationMode: ChatHeaderMode
  activeConvProjectId?: string | null
  activeConvProjectName?: string | null
  workspaceFolderName?: string | null
  workspacePath?: string | null
  railCollapsed?: boolean
  onExpandRail?: () => void
}

export function ChatHeaderLeft({
  headerTitle,
  conversationMode,
  activeConvProjectId,
  activeConvProjectName,
  workspaceFolderName,
  workspacePath,
  railCollapsed = false,
  onExpandRail,
}: ChatHeaderLeftProps) {
  const { t } = useI18n()
  const resolvedTitle = headerTitle.trim() || t('header.untitledChat')
  const workspaceLabel = workspaceFolderName || workspacePath || null

  return (
    <div className="chat-header-left" data-testid="chat-header-left">
      {railCollapsed && onExpandRail && (
        <button
          type="button"
          className="orin-glass-pill chat-header-left__expand-btn"
          data-testid="header-expand-rail-button"
          aria-label={t('header.expandRail')}
          title={t('header.expandRail')}
          onClick={onExpandRail}
        >
          <svg
            width="15"
            height="15"
            viewBox="0 0 16 16"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            aria-hidden="true"
          >
            <rect x="2" y="2.5" width="12" height="11" rx="2" />
            <path d="M6 2.5v11" />
          </svg>
        </button>
      )}

      {conversationMode === 'code' && (
        <span
          className="chat__code-badge chat-header-left__code-badge"
          data-testid="orin-code-badge"
          title={t('common.nav.newCode')}
        >
          {'>_'}
          <span className="visually-hidden"> {t('common.nav.newCode')}</span>
        </span>
      )}

      {conversationMode === 'code' && workspaceLabel && (
        <span
          className="visually-hidden"
          data-testid="orin-code-workspace-chip"
          title={workspacePath ?? undefined}
        >
          {workspaceLabel}
        </span>
      )}

      <nav className="chat-header-left__breadcrumb" aria-label={t('common.a11y.breadcrumb')}>
        {activeConvProjectId && activeConvProjectName ? (
          <>
            <Link
              to={`/projects/${encodeURIComponent(activeConvProjectId)}`}
              className="chat__workspace-chip chat-header-left__project"
              data-testid="conversation-project-badge"
              title={activeConvProjectName}
            >
              {activeConvProjectName}
            </Link>
            <span className="chat-header-left__sep" aria-hidden="true">
              /
            </span>
          </>
        ) : null}

        <h1 className="chat-header-left__title" title={resolvedTitle}>
          {resolvedTitle}
        </h1>
      </nav>
    </div>
  )
}
