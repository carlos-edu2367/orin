import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type MutableRefObject, type SetStateAction } from 'react'
import type { NavigateFunction } from 'react-router-dom'
import type { ApiClient } from '../../../api/client'
import { ApiError } from '../../../api/errors'
import {
  createConversation,
  listConversationPermissionGrants,
  listConversations,
  revokeConversationPermissionGrant,
  submitToolPermission,
  type Conversation,
  type ConversationMessage,
  type ConversationPermissionGrant,
  type ConversationTurn,
} from '../../../api/conversations'
import type { CodePermissionMode } from '../../../api/codeMode'
import { approveMcpServer } from '../../../api/mcp'
import { approvePlugin } from '../../../api/plugins'
import { enqueueMessage } from '../../../api/sessionTools'
import type { ActivityStoreState } from '../activityReducer'
import type { ConversationActivityEvent, ToolPermissionDecision } from '../activityTypes'
import type { CodePermissionDockDecision, DockToolPermissionRequest } from '../CodePermissionDock'
import type { CodeSessionProposalDecision } from '../CodeSessionProposalCard'
import type { UserQuestionAnswer } from '../UserQuestionCard'
import { pendingMessageId } from '../pendingMessageId'
import { collectDurableSettledPermissions } from '../permissionState'
import { QUESTION_ANSWERS_HEADER } from './useTurnProjection'
import { hasPendingAttentionInUi, setActiveScreenPendingAttention } from '../../notifications/pendingAttention'
import { notifyConversationsUpdated, updateSessionState } from '../../sessions/sessionStore'

export type UseChatApprovalsOptions = {
  client: ApiClient
  conversationId: string
  projectId?: string
  conversation: Conversation | null
  activity: ActivityStoreState
  activeTurn: ConversationTurn | null
  running: boolean
  codePermissionMode: CodePermissionMode
  changeCodePermissionMode: (next: CodePermissionMode) => void
  openQuestionTurnIds: ReadonlySet<string>
  closedQuestionEventIds: ReadonlySet<string>
  cancelledTurnIds: ReadonlySet<string>
  decidedPlanKeys: ReadonlySet<string>
  resolvedPermissionDecisions: ReadonlyMap<string, 'allowed' | 'denied'>
  setResolvedPermissionDecisions: Dispatch<SetStateAction<Map<string, 'allowed' | 'denied'>>>
  setDecidedPlanKeys: Dispatch<SetStateAction<Set<string>>>
  setAnsweredQuestionEventIds: Dispatch<SetStateAction<ReadonlySet<string>>>
  setAnswerQueueIds: Dispatch<SetStateAction<ReadonlySet<string>>>
  setPendingUserMessage: Dispatch<SetStateAction<ConversationMessage | null>>
  setChats: Dispatch<SetStateAction<Array<{ conversation_id: string; title: string; state: string }>>>
  setError: Dispatch<SetStateAction<string | null>>
  pendingAttentionStateRef: MutableRefObject<{ conversationId: string; pending: boolean }>
  isLiveTurn: (turnId: string | undefined | null) => boolean
  sendChatMessage: (text: string, uploadIds?: string[]) => Promise<unknown>
  loadSnapshot: (resetActivity: boolean) => Promise<Conversation>
  navigate: NavigateFunction
}

export function useChatApprovals({
  client,
  conversationId,
  projectId,
  conversation,
  activity,
  activeTurn,
  running,
  codePermissionMode,
  changeCodePermissionMode,
  openQuestionTurnIds,
  closedQuestionEventIds,
  cancelledTurnIds,
  decidedPlanKeys,
  resolvedPermissionDecisions,
  setResolvedPermissionDecisions,
  setDecidedPlanKeys,
  setAnsweredQuestionEventIds,
  setAnswerQueueIds,
  setPendingUserMessage,
  setChats,
  setError,
  pendingAttentionStateRef,
  isLiveTurn,
  sendChatMessage,
  loadSnapshot,
  navigate,
}: UseChatApprovalsOptions) {
  const questionSubmitInFlightRef = useRef(false)
  const [conversationGrants, setConversationGrants] = useState<ConversationPermissionGrant[]>([])

  const durableSettledPermissions = useMemo(
    () => collectDurableSettledPermissions(activity.events),
    [activity.events],
  )

  const pendingToolPermissions = useMemo<DockToolPermissionRequest[]>(() => {
    const map = new Map<string, DockToolPermissionRequest>()
    const rawPendingFromState = (activity as { pendingPermissions?: DockToolPermissionRequest[] }).pendingPermissions
    if (Array.isArray(rawPendingFromState)) {
      for (const req of rawPendingFromState) {
        if (
          req &&
          req.requestId &&
          (req.state ?? 'pending') === 'pending' &&
          req.toolName !== 'exit_plan_mode' &&
          !req.planApproval &&
          !resolvedPermissionDecisions.has(req.requestId) &&
          !durableSettledPermissions.has(req.requestId)
        ) {
          map.set(req.requestId, req)
        }
      }
    }
    for (const event of activity.events) {
      const req = event.toolPermission as DockToolPermissionRequest | undefined
      if (!req || !req.requestId) continue
      if (req.toolName === 'exit_plan_mode' || req.planApproval || event.planApproval) continue
      const turnId = req.turnId ?? event.turnId
      const isSettled =
        resolvedPermissionDecisions.has(req.requestId) ||
        durableSettledPermissions.has(req.requestId) ||
        req.state === 'allowed' ||
        req.state === 'denied' ||
        event.state === 'completed' ||
        event.state === 'failed' ||
        event.state === 'cancelled' ||
        (turnId ? cancelledTurnIds.has(turnId) || !openQuestionTurnIds.has(turnId) : false)
      if (isSettled) {
        map.delete(req.requestId)
      } else {
        map.set(req.requestId, { ...req, turnId })
      }
    }
    return Array.from(map.values())
  }, [activity, cancelledTurnIds, durableSettledPermissions, openQuestionTurnIds, resolvedPermissionDecisions])

  const hasPendingAttention = hasPendingAttentionInUi({
    pendingToolPermissions,
    openQuestionTurnIds,
  })
  const hasPendingApproval = hasPendingAttention

  useEffect(() => {
    pendingAttentionStateRef.current = {
      conversationId,
      pending: hasPendingAttention,
    }
    setActiveScreenPendingAttention(conversationId, hasPendingAttention)
    return () => {
      setActiveScreenPendingAttention(conversationId, false)
    }
  }, [conversationId, hasPendingAttention, pendingAttentionStateRef])

  const refreshConversationGrants = useCallback(async () => {
    if (!conversationId) return
    try {
      const result = await listConversationPermissionGrants(client, conversationId)
      setConversationGrants(result.grants)
    } catch {
      // Older backends or mocked test clients without /permission-grants stay quiet.
    }
  }, [client, conversationId])

  useEffect(() => {
    let active = true
    if (!conversationId) return
    void listConversationPermissionGrants(client, conversationId)
      .then((result) => {
        if (active) setConversationGrants(result.grants)
      })
      .catch(() => {
        if (active) setConversationGrants([])
      })
    return () => {
      active = false
    }
  }, [client, conversationId])

  const handleRevokeConversationGrant = useCallback(
    async (grantId: string) => {
      await revokeConversationPermissionGrant(client, conversationId, grantId)
      setConversationGrants((current) => current.filter((item) => item.grant_id !== grantId))
    },
    [client, conversationId],
  )

  const submitQuestionAnswers = useCallback(
    async (event: ConversationActivityEvent, answers: UserQuestionAnswer[]) => {
      if (
        !event.questions ||
        !event.turnId ||
        !openQuestionTurnIds.has(event.turnId) ||
        closedQuestionEventIds.has(event.eventId) ||
        running ||
        questionSubmitInFlightRef.current
      ) {
        return
      }
      questionSubmitInFlightRef.current = true
      const byId = new Map(event.questions.map((question) => [question.id, question]))
      const text = [QUESTION_ANSWERS_HEADER]
      for (const answer of answers) {
        const question = byId.get(answer.id)
        if (!question) continue
        const labels = answer.selected
          .map((id) => question.options.find((option) => option.id === id)?.label)
          .filter((label): label is string => Boolean(label))
        text.push(`\n${question.question}\n${labels.length ? `Seleção: ${labels.join(', ')}` : 'Seleção: nenhuma'}`)
        const note = answer.note.trim()
        if (note) text.push(`Observação: ${note}`)
      }
      const response = text.join('\n').trim()
      setError(null)
      const isLiveActiveTurn = Boolean(conversationId && isLiveTurn(event.turnId))
      const answeredEventId = event.eventId
      if (isLiveActiveTurn) {
        setAnsweredQuestionEventIds((current) => new Set(current).add(answeredEventId))
      } else {
        setPendingUserMessage({
          message_id: pendingMessageId(),
          role: 'user',
          content: response,
          status: 'completed',
          retryable: false,
          attachments: [],
          command: null,
        })
      }
      try {
        if (isLiveActiveTurn) {
          const receipt = await enqueueMessage(client, conversationId, response)
          const queueId = receipt.queueId
          if (queueId) setAnswerQueueIds((current) => new Set(current).add(queueId))
        } else {
          await sendChatMessage(response)
        }
        await loadSnapshot(false)
        void listConversations(client)
          .then((value) => setChats(value.items))
          .catch(() => undefined)
      } catch (caught) {
        if (isLiveActiveTurn) {
          setAnsweredQuestionEventIds((current) => {
            const next = new Set(current)
            next.delete(answeredEventId)
            return next
          })
        } else {
          setPendingUserMessage(null)
        }
        setError('Não foi possível enviar as respostas. Tente novamente.')
        throw caught
      } finally {
        questionSubmitInFlightRef.current = false
      }
    },
    [
      client,
      closedQuestionEventIds,
      conversationId,
      isLiveTurn,
      loadSnapshot,
      openQuestionTurnIds,
      running,
      sendChatMessage,
      setAnswerQueueIds,
      setAnsweredQuestionEventIds,
      setChats,
      setError,
      setPendingUserMessage,
    ],
  )

  const submitMcpApproval = useCallback(
    async (event: ConversationActivityEvent, secrets: Record<string, string>) => {
      if (!event.mcpApproval || !event.turnId || !openQuestionTurnIds.has(event.turnId) || running) return
      const server = event.mcpApproval
      setError(null)
      try {
        await approveMcpServer(client, server.server_id, secrets)
      } catch (caught) {
        setError(`Não foi possível conectar ${server.display_name}. Tente novamente.`)
        throw caught
      }
      const response = `Conectei o servidor ${server.display_name}.`
      setPendingUserMessage({
        message_id: pendingMessageId(),
        role: 'user',
        content: response,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      })
      try {
        await sendChatMessage(response)
        await loadSnapshot(false)
        void listConversations(client)
          .then((value) => setChats(value.items))
          .catch(() => undefined)
      } catch (caught) {
        setPendingUserMessage(null)
        setError('A conexão foi concluída, mas não foi possível avisar o agente. Tente novamente.')
        throw caught
      }
    },
    [client, loadSnapshot, openQuestionTurnIds, running, sendChatMessage, setChats, setError, setPendingUserMessage],
  )

  const declineMcpApproval = useCallback(
    async (event: ConversationActivityEvent) => {
      if (!event.mcpApproval || !event.turnId || !openQuestionTurnIds.has(event.turnId) || running) return
      const response = `Não quero conectar o servidor ${event.mcpApproval.display_name} agora.`
      setError(null)
      setPendingUserMessage({
        message_id: pendingMessageId(),
        role: 'user',
        content: response,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      })
      try {
        await sendChatMessage(response)
        await loadSnapshot(false)
        void listConversations(client)
          .then((value) => setChats(value.items))
          .catch(() => undefined)
      } catch (caught) {
        setPendingUserMessage(null)
        setError('Não foi possível registrar a recusa. Tente novamente.')
        throw caught
      }
    },
    [client, loadSnapshot, openQuestionTurnIds, running, sendChatMessage, setChats, setError, setPendingUserMessage],
  )

  const submitPluginApproval = useCallback(
    async (event: ConversationActivityEvent) => {
      if (!event.pluginApproval || !event.turnId || !openQuestionTurnIds.has(event.turnId) || running) return
      await approvePlugin(client, event.pluginApproval.plugin_id)
      const response = `Instalei o plugin ${event.pluginApproval.display_name}.`
      setPendingUserMessage({
        message_id: pendingMessageId(),
        role: 'user',
        content: response,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      })
      await sendChatMessage(response)
      await loadSnapshot(false)
    },
    [client, loadSnapshot, openQuestionTurnIds, running, sendChatMessage, setPendingUserMessage],
  )

  const declinePluginApproval = useCallback(
    async (event: ConversationActivityEvent) => {
      if (!event.pluginApproval || !event.turnId || !openQuestionTurnIds.has(event.turnId) || running) return
      const response = `Não quero instalar o plugin ${event.pluginApproval.display_name} agora.`
      setPendingUserMessage({
        message_id: pendingMessageId(),
        role: 'user',
        content: response,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      })
      await sendChatMessage(response)
      await loadSnapshot(false)
    },
    [loadSnapshot, openQuestionTurnIds, running, sendChatMessage, setPendingUserMessage],
  )

  const submitCodeSessionProposal = useCallback(
    async (event: ConversationActivityEvent, decision: CodeSessionProposalDecision) => {
      if (!event.codeSessionProposal) return
      setError(null)
      const convProjectId = (conversation as { project_id?: string | null } | null)?.project_id ?? null
      const targetProjectId = decision.project_id ?? convProjectId ?? projectId ?? null
      try {
        const receipt = await createConversation(client, {
          message: decision.prompt,
          provider: decision.provider,
          model_id: decision.model_id,
          project_id: targetProjectId,
          workspace_path: decision.workspace_path,
          workspace_acknowledged_risk: true,
          mode: 'code',
          permission_mode: decision.permission_mode,
        })
        try {
          localStorage.setItem(
            `orin.launched-code-session.${event.codeSessionProposal.proposal_id}`,
            JSON.stringify({
              conversation_id: receipt.conversation_id,
              project_id: targetProjectId,
              title: decision.title,
            }),
          )
        } catch {
          // Ignore storage write errors
        }
        const nextUrl = targetProjectId
          ? `/projects/${encodeURIComponent(targetProjectId)}/chats/${encodeURIComponent(receipt.conversation_id)}`
          : `/chats/${encodeURIComponent(receipt.conversation_id)}`
        updateSessionState(receipt.conversation_id, receipt.state || 'queued')
        notifyConversationsUpdated()
        navigate(nextUrl)
      } catch (caught) {
        setError('Não foi possível iniciar a sessão no Orin Code. Tente novamente.')
        throw caught
      }
    },
    [client, conversation, navigate, projectId, setError],
  )

  const declineCodeSessionProposal = useCallback(
    async (event: ConversationActivityEvent) => {
      if (!event.codeSessionProposal || running) return
      const response = 'Prefiro continuar por aqui no Chat sem abrir o Orin Code.'
      setError(null)
      setPendingUserMessage({
        message_id: pendingMessageId(),
        role: 'user',
        content: response,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      })
      try {
        await sendChatMessage(response)
        await loadSnapshot(false)
      } catch (caught) {
        setPendingUserMessage(null)
        setError('Não foi possível registrar sua escolha. Tente novamente.')
        throw caught
      }
    },
    [loadSnapshot, running, sendChatMessage, setError, setPendingUserMessage],
  )

  const handlePermissionSubmitFailure = useCallback(
    (requestId: string, caught: unknown) => {
      if (caught instanceof ApiError && (caught.status === 404 || caught.status === 409)) {
        // Request already expired, was cancelled, or was answered in another surface (e.g. Discord/other tab).
        // Dismiss the stale card immediately and reconcile with the server snapshot instead of trapping the user.
        setResolvedPermissionDecisions((current) => {
          const next = new Map(current)
          if (!next.has(requestId)) next.set(requestId, 'denied')
          return next
        })
        void loadSnapshot(false).catch(() => undefined)
        setError(
          caught.code === 'permission_request_already_resolved'
            ? 'Esta permissão já foi respondida.'
            : 'Esta solicitação de permissão expirou ou já foi respondida.',
        )
        return
      }
      setResolvedPermissionDecisions((current) => {
        const next = new Map(current)
        next.delete(requestId)
        return next
      })
      if (caught instanceof ApiError && caught.status === 400) {
        setError('Esta ação aceita apenas aprovar uma vez ou negar.')
        return
      }
      setError('Não foi possível enviar a decisão de permissão. Tente novamente.')
    },
    [loadSnapshot, setError, setResolvedPermissionDecisions],
  )

  const submitToolPermissionDecision = useCallback(
    async (event: ConversationActivityEvent, decision: ToolPermissionDecision) => {
      const request = event.toolPermission
      const turnId = request?.turnId ?? event.turnId
      if (!request || !turnId || !openQuestionTurnIds.has(turnId)) return
      setError(null)
      const resolvedState: 'allowed' | 'denied' = decision === 'deny' ? 'denied' : 'allowed'
      setResolvedPermissionDecisions((current) => {
        const next = new Map(current)
        next.set(request.requestId, resolvedState)
        return next
      })
      try {
        await submitToolPermission(client, conversationId, turnId, request.requestId, decision)
        if (decision === 'allow_conversation') {
          void refreshConversationGrants()
        }
      } catch (caught) {
        handlePermissionSubmitFailure(request.requestId, caught)
      }
    },
    [
      client,
      conversationId,
      handlePermissionSubmitFailure,
      openQuestionTurnIds,
      refreshConversationGrants,
      setError,
      setResolvedPermissionDecisions,
    ],
  )

  const handleResolveDockPermission = useCallback(
    async (requestId: string, decisionPayload: CodePermissionDockDecision) => {
      const targetReq = pendingToolPermissions.find((req) => req.requestId === requestId)
      const turnId = targetReq?.turnId ?? activeTurn?.turn_id
      if (!turnId) return
      const editsForSession = decisionPayload.behavior === 'allow' && decisionPayload.kind === 'edits'
      const apiDecision: ToolPermissionDecision =
        decisionPayload.behavior === 'deny'
          ? 'deny'
          : editsForSession
            ? 'allow_once'
            : decisionPayload.scope === 'project' || decisionPayload.scope === 'session'
              ? 'allow_always'
              : 'allow_once'
      if (editsForSession && codePermissionMode !== 'accept_edits') changeCodePermissionMode('accept_edits')
      const resolvedState: 'allowed' | 'denied' = apiDecision === 'deny' ? 'denied' : 'allowed'
      setError(null)
      setResolvedPermissionDecisions((current) => {
        const next = new Map(current)
        next.set(requestId, resolvedState)
        return next
      })
      try {
        await submitToolPermission(client, conversationId, turnId, requestId, apiDecision, decisionPayload.reason)
      } catch (caught) {
        handlePermissionSubmitFailure(requestId, caught)
      }
    },
    [
      activeTurn?.turn_id,
      changeCodePermissionMode,
      client,
      codePermissionMode,
      conversationId,
      handlePermissionSubmitFailure,
      pendingToolPermissions,
      setError,
      setResolvedPermissionDecisions,
    ],
  )

  const handleApprovePlanAcceptEdits = useCallback(
    async (event: ConversationActivityEvent) => {
      const request = event.toolPermission
      const turnId = request?.turnId ?? event.turnId
      if (turnId && (!openQuestionTurnIds.has(turnId) || decidedPlanKeys.has(turnId))) return
      if (decidedPlanKeys.has(event.eventId)) return
      setError(null)
      setDecidedPlanKeys((current) => {
        const next = new Set(current)
        next.add(event.eventId)
        if (turnId) next.add(turnId)
        return next
      })
      changeCodePermissionMode('accept_edits')
      if (request && turnId) {
        await submitToolPermission(client, conversationId, turnId, request.requestId, 'allow_always')
        await loadSnapshot(false)
        return
      }
      const response = 'Plano aprovado. Pode prosseguir com accept edits.'
      setPendingUserMessage({
        message_id: pendingMessageId(),
        role: 'user',
        content: response,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      })
      await sendChatMessage(response)
      await loadSnapshot(false)
    },
    [
      changeCodePermissionMode,
      client,
      conversationId,
      decidedPlanKeys,
      loadSnapshot,
      openQuestionTurnIds,
      sendChatMessage,
      setDecidedPlanKeys,
      setError,
      setPendingUserMessage,
    ],
  )

  const handleApprovePlanAskPermissions = useCallback(
    async (event: ConversationActivityEvent) => {
      const request = event.toolPermission
      const turnId = request?.turnId ?? event.turnId
      if (turnId && (!openQuestionTurnIds.has(turnId) || decidedPlanKeys.has(turnId))) return
      if (decidedPlanKeys.has(event.eventId)) return
      setError(null)
      setDecidedPlanKeys((current) => {
        const next = new Set(current)
        next.add(event.eventId)
        if (turnId) next.add(turnId)
        return next
      })
      changeCodePermissionMode('ask_permissions')
      if (request && turnId) {
        await submitToolPermission(client, conversationId, turnId, request.requestId, 'allow_once')
        await loadSnapshot(false)
        return
      }
      const response = 'Plano aprovado. Pode prosseguir pedindo permissão para edições.'
      setPendingUserMessage({
        message_id: pendingMessageId(),
        role: 'user',
        content: response,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      })
      await sendChatMessage(response)
      await loadSnapshot(false)
    },
    [
      changeCodePermissionMode,
      client,
      conversationId,
      decidedPlanKeys,
      loadSnapshot,
      openQuestionTurnIds,
      sendChatMessage,
      setDecidedPlanKeys,
      setError,
      setPendingUserMessage,
    ],
  )

  const handleRequestPlanChanges = useCallback(
    async (feedback: string, event: ConversationActivityEvent) => {
      const request = event.toolPermission
      const turnId = request?.turnId ?? event.turnId
      if (turnId && (!openQuestionTurnIds.has(turnId) || decidedPlanKeys.has(turnId))) return
      if (decidedPlanKeys.has(event.eventId)) return
      setError(null)
      setDecidedPlanKeys((current) => {
        const next = new Set(current)
        next.add(event.eventId)
        if (turnId) next.add(turnId)
        return next
      })
      if (request && turnId) {
        await submitToolPermission(client, conversationId, turnId, request.requestId, 'deny')
      }
      const normalizedFeedback = feedback.trim()
      setPendingUserMessage({
        message_id: pendingMessageId(),
        role: 'user',
        content: normalizedFeedback,
        status: 'completed',
        retryable: false,
        attachments: [],
        command: null,
      })
      await sendChatMessage(normalizedFeedback)
      await loadSnapshot(false)
    },
    [
      client,
      conversationId,
      decidedPlanKeys,
      loadSnapshot,
      openQuestionTurnIds,
      sendChatMessage,
      setDecidedPlanKeys,
      setError,
      setPendingUserMessage,
    ],
  )

  return {
    pendingToolPermissions,
    hasPendingAttention,
    hasPendingApproval,
    conversationGrants,
    refreshConversationGrants,
    handleRevokeConversationGrant,
    submitQuestionAnswers,
    submitMcpApproval,
    declineMcpApproval,
    submitPluginApproval,
    declinePluginApproval,
    submitCodeSessionProposal,
    declineCodeSessionProposal,
    submitToolPermissionDecision,
    handleResolveDockPermission,
    handleApprovePlanAcceptEdits,
    handleApprovePlanAskPermissions,
    handleRequestPlanChanges,
  }
}
