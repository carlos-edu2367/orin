import {
  THEME_PART_NAMES,
  THEME_PARTS_CONTRACT,
  partCssVar,
  type ThemePartName,
  type ThemePartProperty,
} from './contract/parts'

export type ProtectedSurfaceCategory =
  | 'conversation'
  | 'scene-and-activity'
  | 'permission-mode'
  | 'dialogs'
  | 'session-and-system'
  | 'secrets'

export interface ProtectedSurfaceEntry {
  readonly id: string
  readonly component: string
  /** POSIX path relative to `frontend/`, e.g. `src/features/conversations/ToolPermissionCard.tsx`. */
  readonly file: string | null
  readonly category: ProtectedSurfaceCategory
  readonly protectedElement: string
  /** How many JSX elements of the file receive the protection. The guard fails when one of them loses it. */
  readonly elements?: number
  readonly hasOrinSeal: boolean
  /** False for surfaces scheduled for later waves (e.g. Wave 2 safe-mode banner, Wave 4 CSS approval). */
  readonly implemented: boolean
  readonly wave?: number
  readonly note?: string
}

export interface ProtectedSurfaceException {
  /** POSIX path relative to `frontend/`, e.g. `src/features/auth/LoginPage.tsx`. */
  readonly file: string
  readonly reason: string
  readonly delegatesTo?: readonly string[]
}

/**
 * Canonical catalog of all protected surfaces (Spec Section 10).
 * This module is the single source of truth for the protected-surfaces guard test.
 */
export const PROTECTED_SURFACE_ENTRIES: readonly ProtectedSurfaceEntry[] = [
  // Conversation surfaces
  {
    id: 'tool-permission-card',
    component: 'ToolPermissionCard',
    file: 'src/features/conversations/ToolPermissionCard.tsx',
    category: 'conversation',
    protectedElement: '<section className="approval-card tool-permission-card">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'code-permission-dock',
    component: 'CodePermissionDock',
    file: 'src/features/conversations/CodePermissionDock.tsx',
    category: 'conversation',
    protectedElement: '<div className="code-perm-dock-wrap"> (direct child of .chat__foot)',
    hasOrinSeal: true,
    implemented: true,
    note: 'Direct child of .chat__foot uses backdrop="transparent" so inner rounded .code-perm-dock paints the opaque card.',
  },
  {
    id: 'conversation-grants-bar',
    component: 'ConversationGrantsBar',
    file: 'src/features/conversations/ConversationGrantsBar.tsx',
    category: 'conversation',
    protectedElement: '<div className="conversation-grants-bar"> (direct child of .chat__foot)',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'mcp-approval-card',
    component: 'McpApprovalCard',
    file: 'src/features/conversations/McpApprovalCard.tsx',
    category: 'conversation',
    protectedElement: '<section className="approval-card">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'mcp-reauth-card',
    component: 'McpReauthCard',
    file: 'src/features/conversations/McpReauthCard.tsx',
    category: 'conversation',
    protectedElement: '<section className="approval-card">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'plan-approval-card',
    component: 'PlanApprovalCard',
    file: 'src/features/conversations/PlanApprovalCard.tsx',
    category: 'conversation',
    protectedElement: '<section className="plan-approval-card ...">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'plugin-approval-card',
    component: 'PluginApprovalCard',
    file: 'src/features/conversations/PluginApprovalCard.tsx',
    category: 'conversation',
    protectedElement: '<section className="approval-card">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'skill-proposal-card',
    component: 'SkillProposalCard',
    file: 'src/features/conversations/SkillProposalCard.tsx',
    category: 'conversation',
    protectedElement: '<section data-testid="skill-proposal-card">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'workspace-trust-card',
    component: 'WorkspaceTrustCard',
    file: 'src/features/conversations/WorkspaceTrustCard.tsx',
    category: 'conversation',
    protectedElement: '<article className="activity-card workspace-trust">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'browser-handoff-card',
    component: 'BrowserHandoffCard',
    file: 'src/features/conversations/BrowserHandoffCard.tsx',
    category: 'conversation',
    protectedElement: '<div data-testid="browser-handoff-card">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'code-session-proposal-card',
    component: 'CodeSessionProposalCard',
    file: 'src/features/conversations/CodeSessionProposalCard.tsx',
    category: 'conversation',
    protectedElement: '<section className="approval-card"> (pending and launched states)',
    elements: 2,
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'authority-action-card',
    component: 'AuthorityActionCard',
    file: 'src/features/conversations/AuthorityActionCard.tsx',
    category: 'conversation',
    protectedElement: '<article className="activity-card authority-action">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'user-question-card',
    component: 'UserQuestionCard',
    file: 'src/features/conversations/UserQuestionCard.tsx',
    category: 'conversation',
    protectedElement: '<section className="user-question-card">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'pulse-proactive-message-extras',
    component: 'PulseProactiveMessageExtras',
    file: 'src/features/conversations/PulseProactiveMessageExtras.tsx',
    category: 'conversation',
    protectedElement: '<div className="pulse-proactive-actions"> and <div className="pulse-proactive-feedback"> (transparent)',
    elements: 2,
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'workbench-preview-trust-confirm',
    component: 'CodeWorkbenchPanel',
    file: 'src/features/conversations/CodeWorkbenchPanel.tsx',
    category: 'conversation',
    protectedElement: '<div className="code-workbench__preview-state is-trust-confirm" role="alertdialog">',
    hasOrinSeal: true,
    implemented: true,
  },

  // Scene and Activity Center
  {
    id: 'scene-decision-card',
    component: 'SceneHud',
    file: 'src/features/conversations/scene/SceneHud.tsx',
    category: 'scene-and-activity',
    protectedElement: '<section className="scene-hud__card scene-decision-card">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'scene-pending-cards',
    component: 'ScenePendingCards',
    file: 'src/features/conversations/scene/ScenePendingCards.tsx',
    category: 'scene-and-activity',
    protectedElement: '<section className="scene-hud__card scene-hud__pending-section">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'orin-activity-center',
    component: 'OrinActivityCenter',
    file: 'src/components/OrinActivityCenter.tsx',
    category: 'scene-and-activity',
    protectedElement: '<section className="orin-activity-center__popover"> (preserve position & z-index)',
    hasOrinSeal: true,
    implemented: true,
  },

  // Permission mode selectors
  {
    id: 'composer-permission-mode',
    component: 'Composer',
    file: 'src/features/conversations/Composer.tsx',
    category: 'permission-mode',
    protectedElement: '<button className="composer__permission-pill ...">',
    hasOrinSeal: false,
    implemented: true,
    note: 'Also sets data-menu-open on <form className="composer"> while command/mention pickers are open.',
  },
  {
    id: 'session-context-popover-permission-mode',
    component: 'SessionContextPopover',
    file: 'src/features/conversations/SessionContextPopover.tsx',
    category: 'permission-mode',
    protectedElement: '<button className="...session-context-popover__permission-pill"> & <div className="session-context-popover__panel">',
    elements: 2,
    hasOrinSeal: false,
    implemented: true,
  },

  // Dialogs and settings approval surfaces
  {
    id: 'mcp-from-repo-dialog',
    component: 'McpFromRepoDialog',
    file: 'src/features/plugins/McpFromRepoDialog.tsx',
    category: 'dialogs',
    protectedElement: '<div className="plugin-dialog"> (inner dialog panel, not backdrop)',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'plugin-install-dialog',
    component: 'PluginInstallDialog',
    file: 'src/features/plugins/PluginInstallDialog.tsx',
    category: 'dialogs',
    protectedElement: '<div className="plugin-dialog"> (inner dialog panel, not backdrop)',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'pipeline-run-form',
    component: 'PipelineRunForm',
    file: 'src/features/pipelines/PipelineRunForm.tsx',
    category: 'dialogs',
    protectedElement: '<section className="pipeline-approval">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'pipeline-detail',
    component: 'PipelineDetail',
    file: 'src/features/pipelines/PipelineDetail.tsx',
    category: 'dialogs',
    protectedElement: '<section className="pipeline-approval">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'mcp-server-form',
    component: 'McpServerForm',
    file: 'src/features/mcp/McpServerForm.tsx',
    category: 'dialogs',
    protectedElement: '<div className="mcp-server-form">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'mcp-scopes-section',
    component: 'McpScopesSection',
    file: 'src/features/codeSettings/McpScopesSection.tsx',
    category: 'dialogs',
    protectedElement: 'Grid <div> around the content of the #mcp-pending card',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'permissions-section',
    component: 'PermissionsSection',
    file: 'src/features/codeSettings/PermissionsSection.tsx',
    category: 'dialogs',
    protectedElement: '<div className="security-ref15">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'trusted-folders-section',
    component: 'TrustedFoldersSection',
    file: 'src/features/codeSettings/TrustedFoldersSection.tsx',
    category: 'dialogs',
    protectedElement: '<ul className="code-settings__rules"> inside #trusted-list card',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'skill-proposals-section',
    component: 'SkillProposalsSection',
    file: 'src/features/skills/SkillProposalsSection.tsx',
    category: 'dialogs',
    protectedElement: '<section data-testid="skill-proposals-section">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'pulse-initiative-card',
    component: 'PulseInitiativeCard',
    file: 'src/features/pulse/PulseInitiativeCard.tsx',
    category: 'dialogs',
    protectedElement: '<motion.article className="pulse-initiative-card">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'browser-section',
    component: 'BrowserSection',
    file: 'src/features/settings/BrowserSection.tsx',
    category: 'dialogs',
    protectedElement: '<section className="installation-status browser-engine">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'pipeline-budget-override',
    component: 'PipelineRunView',
    file: 'src/features/pipelines/PipelineRunView.tsx',
    category: 'dialogs',
    protectedElement: '<section data-testid="budget-override">',
    hasOrinSeal: true,
    implemented: true,
  },
  {
    id: 'plugin-hooks-consent',
    component: 'PluginCard',
    file: 'src/features/plugins/PluginCard.tsx',
    category: 'dialogs',
    protectedElement: '<button className="plugin-card__hooks-toggle">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'schedule-full-autonomy',
    component: 'SchedulesPage',
    file: 'src/features/schedules/SchedulesPage.tsx',
    category: 'permission-mode',
    protectedElement: '<div data-testid="schedule-full-autonomy-section">',
    hasOrinSeal: false,
    implemented: true,
  },

  // Session and system surfaces
  {
    id: 'auth-layout',
    component: 'AuthLayout',
    file: 'src/features/auth/AuthLayout.tsx',
    category: 'session-and-system',
    protectedElement: '<main className="auth-page">',
    hasOrinSeal: false,
    implemented: true,
    note: 'Wraps LoginPage, SetupPage, ChangePasswordPage, and AcceptInvitePage.',
  },
  {
    id: 'app-error-boundary',
    component: 'AppErrorBoundary',
    file: 'src/components/AppErrorBoundary.tsx',
    category: 'session-and-system',
    protectedElement: '<ProtectedSurface as="main"> (unavailable and unexpected error screens)',
    elements: 2,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'theme-safe-mode-banner',
    component: 'ThemeSafeModeBanner',
    file: 'src/features/themes/ThemeSafeModeBanner.tsx',
    category: 'session-and-system',
    protectedElement: '<aside className="update-banner theme-recovery-banner"> (safe-mode and theme-error recovery banner)',
    hasOrinSeal: false,
    implemented: true,
    wave: 2,
  },
  {
    id: 'theme-css-approval-dialog',
    component: 'ThemeCssApprovalDialog',
    file: 'src/features/themes/css/ThemeCssApprovalDialog.tsx',
    category: 'session-and-system',
    protectedElement: '<ProtectedSurface as="div" role="dialog" className="session-dialog theme-css-approval__dialog"> with <OrinProtectedSeal />',
    elements: 1,
    hasOrinSeal: true,
    implemented: true,
    wave: 4,
  },

  // Secrets (type="password" forms)
  {
    id: 'anthropic-setup',
    component: 'AnthropicSetup',
    file: 'src/features/providers/AnthropicSetup.tsx',
    category: 'secrets',
    protectedElement: '<form className="ollama-flow">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'custom-provider-setup',
    component: 'CustomProviderSetup',
    file: 'src/features/providers/CustomProviderSetup.tsx',
    category: 'secrets',
    protectedElement: '<form className="ollama-flow custom-provider-flow">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'nvidia-setup',
    component: 'NvidiaSetup',
    file: 'src/features/providers/NvidiaSetup.tsx',
    category: 'secrets',
    protectedElement: '<form className="ollama-flow nvidia-flow">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'ollama-setup',
    component: 'OllamaSetup',
    file: 'src/features/providers/OllamaSetup.tsx',
    category: 'secrets',
    protectedElement: '<form className="ollama-flow">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'omniroute-setup',
    component: 'OmniRouteSetup',
    file: 'src/features/providers/OmniRouteSetup.tsx',
    category: 'secrets',
    protectedElement: '<form className="omniroute-flow">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'opencode-setup',
    component: 'OpenCodeSetup',
    file: 'src/features/providers/OpenCodeSetup.tsx',
    category: 'secrets',
    protectedElement: '<form className="ollama-flow">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'provider-detail',
    component: 'ProviderDetail',
    file: 'src/features/providers/ProviderDetail.tsx',
    category: 'secrets',
    protectedElement: '<form className="provider-panel__form">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'provider-key-list',
    component: 'ProviderKeyList',
    file: 'src/features/providers/ProviderKeyList.tsx',
    category: 'secrets',
    protectedElement: '<div className="provider-key-list__section provider-key-list__add">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'provider-settings-page',
    component: 'ProviderSettingsPage',
    file: 'src/features/providers/ProviderSettingsPage.tsx',
    category: 'secrets',
    protectedElement: '<form className="provider-panel__form">, <div className="omniroute-flow__fields">, <div className="ollama-flow__connection">',
    elements: 3,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'discord-connection-panel',
    component: 'DiscordConnectionPanel',
    file: 'src/features/mcp/DiscordConnectionPanel.tsx',
    category: 'secrets',
    protectedElement: 'Bot token field (<div className="connections-inspector__field">) and dedicated route bot token container',
    elements: 2,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'orin-pc-page',
    component: 'OrinPcPage',
    file: 'src/features/orin-pc/OrinPcPage.tsx',
    category: 'secrets',
    protectedElement: '<form className="orin-pc-form">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'orin-pc-settings-modal',
    component: 'OrinPcSettingsModal',
    file: 'src/features/orin-pc/OrinPcSettingsModal.tsx',
    category: 'secrets',
    protectedElement: '<div className="orin-pc-modal"> (inner modal panel, not backdrop)',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'quick-model-setup',
    component: 'QuickModelSetup',
    file: 'src/features/providers/QuickModelSetup.tsx',
    category: 'secrets',
    protectedElement: 'API key field (<div className="quick-setup__field">) and advanced local API key field',
    elements: 2,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'subscription-cli-cards',
    component: 'SubscriptionCliCards',
    file: 'src/features/providers/SubscriptionCliCards.tsx',
    category: 'secrets',
    protectedElement: 'OAuth code paste container (<div className="cli-setup-card__code-box">)',
    elements: 1,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'antigravity-setup',
    component: 'AntigravitySetup',
    file: 'src/features/providers/AntigravitySetup.tsx',
    category: 'secrets',
    protectedElement: 'Guided OAuth code paste container (<div className="cli-setup-card__code-box">)',
    elements: 1,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'desktop-remote-access-card',
    component: 'DesktopRemoteAccessCard',
    file: 'src/features/settings/DesktopRemoteAccessCard.tsx',
    category: 'secrets',
    protectedElement: '<form className="remote-access-card__setup"> , <form className="remote-access-card__password-change"> and the pairing QR panel',
    elements: 3,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'web-search-section',
    component: 'WebSearchSection',
    file: 'src/features/settings/WebSearchSection.tsx',
    category: 'secrets',
    protectedElement: '<form> containing the Brave/SearXNG secret input',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'shared-pool-panel',
    component: 'SharedPoolPanel',
    file: 'src/features/users/SharedPoolPanel.tsx',
    category: 'secrets',
    protectedElement: '<form className="users-pool-form">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'devices-and-keys',
    component: 'DevicesAndKeysSection',
    file: 'src/features/settings/DevicesAndKeysSection.tsx',
    category: 'secrets',
    protectedElement: 'Pairing code panel and revealed access token',
    elements: 2,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'magic-invites-panel',
    component: 'MagicInvitesPanel',
    file: 'src/features/users/MagicInvitesPanel.tsx',
    category: 'secrets',
    protectedElement: '<div data-testid="created-invite-banner">',
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'code-mode-default-autonomy',
    component: 'RuntimeSettingsPage',
    file: 'src/features/settings/RuntimeSettingsPage.tsx',
    category: 'permission-mode',
    protectedElement: '<section className="runtime-settings code-mode-settings"> with the default autonomy',
    elements: 1,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'rewind-without-backup',
    component: 'RewindPicker',
    file: 'src/features/conversations/RewindPicker.tsx',
    category: 'conversation',
    protectedElement: '<ProtectedSurface className="rewind-picker__unbacked">: the restore that cannot be undone',
    elements: 1,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'turn-rewind-confirm',
    component: 'TurnTimeline',
    file: 'src/features/conversations/TurnTimeline.tsx',
    category: 'conversation',
    protectedElement: '<ProtectedSurface data-testid="rewind-confirm-bar">',
    elements: 1,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'cli-accounts-login',
    component: 'CliAccountsPanel',
    file: 'src/features/providers/CliAccountsPanel.tsx',
    category: 'secrets',
    protectedElement: '<form className="cli-accounts-panel__login-box"> with the OAuth link and code',
    elements: 1,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'merge-conflict-card',
    component: 'MergeConflictCard',
    file: 'src/features/conversations/MergeConflictCard.tsx',
    category: 'conversation',
    protectedElement: '<article className="merge-card">: discarding the worktree cannot be undone',
    elements: 1,
    hasOrinSeal: false,
    implemented: true,
  },
  {
    id: 'users-section-reveal',
    component: 'UsersSection',
    file: 'src/features/users/UsersSection.tsx',
    category: 'secrets',
    protectedElement: '<div className="users-reveal"> with the one-time password',
    elements: 1,
    hasOrinSeal: false,
    implemented: true,
  },
] as const

/**
 * Justified exceptions for files that contain `type="password"` or call an approval API
 * while delegating visual rendering to an already-protected surface (or non-security flow).
 */
export const PROTECTED_SURFACE_EXCEPTIONS: readonly ProtectedSurfaceException[] = [
  {
    file: 'src/app/Home.tsx',
    reason: 'Saves the permission mode picked in the Composer, whose selector is protected.',
    delegatesTo: ['src/features/conversations/Composer.tsx'],
  },
  {
    file: 'src/features/auth/LoginPage.tsx',
    reason: 'Rendered entirely inside AuthLayout, which marks the root auth surface as protected.',
    delegatesTo: ['src/features/auth/AuthLayout.tsx'],
  },
  {
    file: 'src/features/auth/SetupPage.tsx',
    reason: 'Rendered entirely inside AuthLayout, which marks the root auth surface as protected.',
    delegatesTo: ['src/features/auth/AuthLayout.tsx'],
  },
  {
    file: 'src/features/auth/ChangePasswordPage.tsx',
    reason: 'Rendered entirely inside AuthLayout, which marks the root auth surface as protected.',
    delegatesTo: ['src/features/auth/AuthLayout.tsx'],
  },
  {
    file: 'src/features/auth/AcceptInvitePage.tsx',
    reason: 'Rendered entirely inside AuthLayout, which marks the root auth surface as protected.',
    delegatesTo: ['src/features/auth/AuthLayout.tsx'],
  },
  {
    file: 'src/features/mcp/McpServerCard.tsx',
    reason: 'Calls approveMcpServer exclusively through McpApprovalCard, which is a protected surface.',
    delegatesTo: ['src/features/conversations/McpApprovalCard.tsx'],
  },
  {
    file: 'src/features/mcp/useMcpOAuth.ts',
    reason: 'Headless OAuth hook; all UI triggers live inside protected MCP surfaces.',
    delegatesTo: [
      'src/features/conversations/McpApprovalCard.tsx',
      'src/features/plugins/McpFromRepoDialog.tsx',
    ],
  },
  {
    file: 'src/features/conversations/hooks/useChatApprovals.ts',
    reason: 'Headless chat approval state hook; all approval UI renders inside protected conversation cards and dock.',
    delegatesTo: [
      'src/features/conversations/ToolPermissionCard.tsx',
      'src/features/conversations/CodePermissionDock.tsx',
      'src/features/conversations/McpApprovalCard.tsx',
      'src/features/conversations/PluginApprovalCard.tsx',
      'src/features/conversations/PlanApprovalCard.tsx',
    ],
  },
  {
    file: 'src/features/conversations/ConversationPane.tsx',
    reason: 'Page orchestrator wiring API callbacks into protected child surfaces (CodePermissionDock, ConversationGrantsBar, Composer, SessionContextPopover, ActivityStream).',
    delegatesTo: [
      'src/features/conversations/CodePermissionDock.tsx',
      'src/features/conversations/ConversationGrantsBar.tsx',
      'src/features/conversations/Composer.tsx',
      'src/features/conversations/SessionContextPopover.tsx',
    ],
  },
  {
    file: 'src/features/pulse/PulseManagePage.tsx',
    reason: 'Page orchestrator passing decidePulseInitiative callback to PulseInitiativeCard, which is protected.',
    delegatesTo: ['src/features/pulse/PulseInitiativeCard.tsx'],
  },
  {
    file: 'src/features/memory/MemoryReviewTab.tsx',
    reason: 'approveMemory curates user-authored memories rather than approving tool execution, plugins, MCPs, or credentials.',
  },
] as const

/**
 * Security/approval API functions monitored by the AST guard test.
 * Any production file calling one of these (outside `src/api/`) must be listed in
 * PROTECTED_SURFACE_ENTRIES (and use ProtectedSurface/useProtectedSurface) or in PROTECTED_SURFACE_EXCEPTIONS.
 */
export const APPROVAL_API_FUNCTIONS: readonly string[] = [
  'submitToolPermission',
  'revokeConversationPermissionGrant',
  'trustConversationWorkspace',
  'updateConversationPermissionMode',
  'approveMcpServer',
  'startMcpOAuth',
  'approvePlugin',
  'approvePipeline',
  'approveSkillProposal',
  'approveProposal',
  'approveMemory',
  'decideMcpServer',
  'decidePulseInitiative',
  'resolvePulseProactiveAction',
  'submitBrowserSecret',
  'changePermissionRule',
  'revokeTrustedFolder',
  'setPluginHooksEnabled',
  'setCodeModeSettings',
  'resumePipelineRun',
  'approveThemeCss',
] as const

/** API calls whose response carries a secret that the caller shows on screen once (password, code, link or token). */
export const SECRET_ISSUING_API_FUNCTIONS: readonly string[] = [
  'createUser',
  'resetUserPassword',
  'createPairingCode',
  'createRemotePairingCode',
  'createAdminInvite',
  'createPat',
  'startCliAccountLogin',
] as const

/**
 * Request options that lift a safeguard. A production file that sets one of them follows the same rule as a caller of
 * APPROVAL_API_FUNCTIONS.
 */
export const APPROVAL_OPTION_NAMES: readonly string[] = [
  'confirm_untrusted',
  'trust_workspace',
  'full_autonomy',
] as const

/**
 * Image positions from Spec Section 6 whose CSS custom properties are reset on protected surfaces.
 */
export const THEME_IMAGE_SLOTS = [
  'app-background',
  'chat-background',
  'sidebar-background',
  'home-hero',
  'mascot',
  'assistant-avatar',
  'sticker-top-right',
  'sticker-bottom-right',
  'empty-state',
] as const

export type ThemeImageSlot = (typeof THEME_IMAGE_SLOTS)[number]

const PROPERTY_TO_ADJUSTMENTS: Readonly<Record<ThemePartProperty, readonly string[]>> = {
  background: ['bg', 'bg-hover', 'bg-active', 'bg-focus', 'bg-disabled'],
  color: ['color', 'color-hover', 'color-active', 'color-focus', 'color-disabled'],
  radius: ['radius', 'radius-hover', 'radius-active', 'radius-focus', 'radius-disabled'],
  border: [
    'border-color',
    'border-width',
    'border-style',
    'border-color-hover',
    'border-color-active',
    'border-color-focus',
    'border-color-disabled',
  ],
  shadow: ['shadow', 'shadow-hover', 'shadow-active', 'shadow-focus', 'shadow-disabled'],
  frame: ['frame', 'frame-source', 'frame-slice', 'frame-width', 'frame-repeat', 'border-image'],
}

const IMAGE_SLOT_SUFFIXES = [
  '',
  '-size',
  '-position',
  '-repeat',
  '-opacity',
  '-veil',
  '-max',
] as const

/**
 * Returns every `--orin-part-<part>-<adjustment>` CSS custom property derived from `parts.json`.
 */
export function getAllPartResetCssVars(): readonly string[] {
  const vars: string[] = []
  for (const partName of THEME_PART_NAMES) {
    const def = THEME_PARTS_CONTRACT.parts[partName as ThemePartName]
    if (!def) continue
    for (const property of def.properties) {
      const adjustments = PROPERTY_TO_ADJUSTMENTS[property] ?? []
      for (const adjustment of adjustments) {
        vars.push(partCssVar(partName, adjustment))
      }
    }
  }
  return vars
}

/**
 * Returns every `--orin-image-<slot>*` CSS custom property derived from Spec Section 6.
 */
export function getAllImageResetCssVars(): readonly string[] {
  const vars: string[] = []
  for (const slot of THEME_IMAGE_SLOTS) {
    for (const suffix of IMAGE_SLOT_SUFFIXES) {
      vars.push(`--orin-image-${slot}${suffix}`)
    }
    if (slot.startsWith('sticker-')) vars.push(`--orin-image-${slot}-motion`, `--orin-image-${slot}-origin`)
  }
  return vars
}

export const THEME_MASCOT_RESET_VARS = [
  '--orin-mascot-accent-soft',
  '--orin-mascot-accent',
  '--orin-mascot-accent-strong',
] as const

/**
 * Returns all CSS custom properties that `styles/protectedSurface.css` must reset to `initial`
 * when a custom theme is active.
 */
export function getAllProtectedResetCssVars(): readonly string[] {
  return [...getAllPartResetCssVars(), ...getAllImageResetCssVars(), ...THEME_MASCOT_RESET_VARS]
}
