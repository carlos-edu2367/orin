import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { ensureFriendConversation } from '../../api/conversations'
import { ApiError } from '../../api/errors'
import {
  ensurePulseConversation,
  listPulses,
  type PulseInstance,
} from '../../api/pulses'
import { useI18n } from '../../i18n'
import { ConversationPane } from '../conversations/ConversationPane'
import '../conversations/pulseChat.css'
import { usePulseLive } from './PulseLiveContext'

export type PulseWorkspacePageProps = {
  client?: ApiClient
}

const PRIMARY_TARGET_KEY = '__primary__'

/**
 * Chat-First Dot-style entry for `/pulse` and `/pulse/:pulseId`.
 *
 * Opens the selected Pulse's primary conversation directly inside the persistent
 * `WorkspaceShell` without an intermediate administrative dashboard. Full
 * initiative history and management remain accessible via `PulseStudioDrawer`
 * and `/pulse/manage`.
 */
export function PulseWorkspacePage({ client }: PulseWorkspacePageProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const { pulseId: routePulseId } = useParams<{ pulseId?: string }>()
  const navigate = useNavigate()
  const { t } = useI18n()
  const {
    pulses,
    primaryPulse,
    loading: pulsesLoading,
    hasLoaded = true,
    upsertPulseLocal,
  } = usePulseLive()

  const activePulse: PulseInstance | null = useMemo(() => {
    if (routePulseId) {
      return pulses.find((item) => item.pulse_id === routePulseId) ?? null
    }
    return primaryPulse ?? pulses[0] ?? null
  }, [pulses, primaryPulse, routePulseId])

  const [resolvedConvByKey, setResolvedConvByKey] = useState<Record<string, string>>({})
  const [fallbackByKey, setFallbackByKey] = useState<Record<string, string>>({})
  const [resolvingKey, setResolvingKey] = useState<string | null>(null)
  const [failedKey, setFailedKey] = useState<string | null>(null)
  const [retryCounter, setRetryCounter] = useState<number>(0)

  const activePulseId = activePulse?.pulse_id ?? null
  const targetKey = routePulseId ?? activePulseId ?? PRIMARY_TARGET_KEY
  const targetPulseId = routePulseId ?? activePulseId ?? null
  const isPrimaryTarget = !routePulseId || Boolean(activePulse?.is_primary)

  const mountedRef = useRef<boolean>(true)
  const requestSeqRef = useRef<number>(0)
  const activeTargetKeyRef = useRef<string>(targetKey)

  useEffect(() => {
    mountedRef.current = true
    return () => {
      mountedRef.current = false
    }
  }, [])

  const immediateConversationId =
    (activePulse?.primary_conversation_id && activePulse.primary_conversation_id.trim()) ||
    resolvedConvByKey[targetKey] ||
    (isPrimaryTarget ? fallbackByKey[targetKey] ?? null : null)

  const resolveConversation = useCallback(
    async (
      requestKey: string,
      requestSeq: number,
      allowFriendFallback: boolean,
      explicitRoutePulseId: string | undefined,
      knownActivePulseId: string | null,
    ) => {
      const isStale = () =>
        !mountedRef.current ||
        requestSeqRef.current !== requestSeq ||
        activeTargetKeyRef.current !== requestKey

      if (isStale()) return
      setResolvingKey(requestKey)
      setFailedKey((prev) => (prev === requestKey ? null : prev))

      try {
        let resolvedPulseId = explicitRoutePulseId ?? knownActivePulseId ?? ''

        if (!resolvedPulseId) {
          try {
            const response = await listPulses(apiClient)
            if (isStale()) return
            const matched =
              response.items.find((item) => item.is_primary) ??
              response.items[0] ??
              null
            if (matched) {
              upsertPulseLocal(matched)
              resolvedPulseId = matched.pulse_id
              if (matched.primary_conversation_id && matched.primary_conversation_id.trim()) {
                const convId = matched.primary_conversation_id.trim()
                setResolvedConvByKey((prev) => ({
                  ...prev,
                  [requestKey]: convId,
                  [matched.pulse_id]: convId,
                }))
                return
              }
            }
          } catch {
            if (isStale()) return
            // Fall through to friend conversation fallback for primary target
          }
        }

        if (resolvedPulseId) {
          try {
            const ensured = await ensurePulseConversation(apiClient, resolvedPulseId)
            if (isStale()) return
            if (ensured.pulse) {
              upsertPulseLocal(ensured.pulse)
            }
            setResolvedConvByKey((prev) => ({
              ...prev,
              [requestKey]: ensured.conversation_id,
              [resolvedPulseId]: ensured.conversation_id,
            }))
            return
          } catch (err) {
            if (isStale()) return
            if (err instanceof ApiError && err.status === 404 && explicitRoutePulseId) {
              navigate('/pulse', { replace: true })
              return
            }
            if (!allowFriendFallback) {
              setFailedKey(requestKey)
              return
            }
            // Fall through to friend conversation fallback only for primary target
          }
        }

        if (!allowFriendFallback) {
          if (!isStale()) {
            setFailedKey(requestKey)
          }
          return
        }

        const fallback = await ensureFriendConversation(apiClient)
        if (isStale()) return
        setFallbackByKey((prev) => ({
          ...prev,
          [requestKey]: fallback.conversation_id,
          ...(resolvedPulseId ? { [resolvedPulseId]: fallback.conversation_id } : {}),
        }))
      } catch {
        if (!isStale()) {
          setFailedKey(requestKey)
        }
      } finally {
        if (mountedRef.current && requestSeqRef.current === requestSeq) {
          setResolvingKey((prev) => (prev === requestKey ? null : prev))
        }
      }
    },
    [apiClient, navigate, upsertPulseLocal],
  )

  useEffect(() => {
    activeTargetKeyRef.current = targetKey
    if (immediateConversationId) return
    if (hasLoaded === false || (pulsesLoading && pulses.length === 0)) return

    let cancelled = false
    const requestKey = targetKey
    const requestSeq = ++requestSeqRef.current
    const allowFriendFallback = isPrimaryTarget
    const explicitRoutePulseId = routePulseId
    const knownActivePulseId = activePulseId

    void Promise.resolve().then(() => {
      if (
        !cancelled &&
        mountedRef.current &&
        requestSeqRef.current === requestSeq &&
        activeTargetKeyRef.current === requestKey
      ) {
        void resolveConversation(
          requestKey,
          requestSeq,
          allowFriendFallback,
          explicitRoutePulseId,
          knownActivePulseId,
        )
      }
    })
    return () => {
      cancelled = true
      requestSeqRef.current += 1
    }
  }, [
    activePulseId,
    hasLoaded,
    immediateConversationId,
    isPrimaryTarget,
    pulses.length,
    pulsesLoading,
    resolveConversation,
    retryCounter,
    routePulseId,
    targetKey,
  ])

  const pulseRoutePath = routePulseId
    ? `/pulse/${encodeURIComponent(routePulseId)}`
    : '/pulse'

  if (immediateConversationId) {
    return (
      <ConversationPane
        key={immediateConversationId}
        conversationId={immediateConversationId}
        client={client}
        variant="page"
        conversationPathOverride={pulseRoutePath}
        pulseIdOverride={targetPulseId}
      />
    )
  }

  const isResolving = resolvingKey === targetKey
  const resolveFailed = failedKey === targetKey

  return (
    <main
      className="pulse-chat-entry-state"
      data-testid="pulse-chat-entry-state"
      aria-label={t('pulse.workspace.title')}
    >
      {resolveFailed ? (
        <>
          <p className="pulse-chat-entry-state__copy" role="alert">
            {t('pulse.workspace.openChatError')}
          </p>
          <div className="pulse-chat-entry-state__actions">
            <button
              type="button"
              className="orin-glass-button orin-glass-button--primary"
              data-testid="pulse-chat-retry-button"
              onClick={() => setRetryCounter((n) => n + 1)}
            >
              {t('pulse.workspace.retryOpenChat')}
            </button>
            <Link
              to="/pulse/manage"
              className="orin-glass-button"
              data-testid="pulse-chat-manage-fallback"
            >
              {t('pulse.studio.manageHistoryLink')}
            </Link>
          </div>
        </>
      ) : (
        <p className="pulse-chat-entry-state__copy" role="status">
          {isResolving || pulsesLoading || hasLoaded === false
            ? t('pulse.workspace.openingChat')
            : t('common.status.loading')}
        </p>
      )}
    </main>
  )
}
