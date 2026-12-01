/**
 * Pure UI selector for R-13 notification suppression.
 *
 * Reuses the exact derived values that ChatPage already passes to render
 * `CodePermissionDock` (`pendingToolPermissions`) and active question/plan/MCP/plugin
 * approval cards (`openQuestionTurnIds`), without maintaining separate state or
 * recalculating timeline/snapshot semantics.
 */
export type PendingAttentionUiState = {
  pendingToolPermissions: ReadonlyArray<unknown>
  openQuestionTurnIds: ReadonlySet<string>
}

export function hasPendingAttentionInUi(state: PendingAttentionUiState): boolean {
  return state.pendingToolPermissions.length > 0 || state.openQuestionTurnIds.size > 0
}
