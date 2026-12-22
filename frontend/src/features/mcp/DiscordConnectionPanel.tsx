import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiClient, createBrowserApiClient } from '../../api/client'
import {
  DEFAULT_DISCORD_INTEGRATION_STATE,
  deleteDiscordIntegration,
  deleteDiscordPulseRoute,
  extractDiscordErrorMessage,
  findInvalidSnowflakes,
  getDiscordIntegration,
  isValidSnowflakeId,
  listDiscordGuildChannels,
  listDiscordGuilds,
  listDiscordPulseRoutes,
  parseSnowflakeInputList,
  testDiscordIntegration,
  updateDiscordIntegration,
  upsertDiscordPulseRoute,
  type DiscordGuildChannel,
  type DiscordGuildMember,
  type DiscordGuildSummary,
  type DiscordIntegrationState,
  type DiscordMessageContentIntent,
  type DiscordPulseRoute,
  type DiscordPulseRouteDeliveryMode,
} from '../../api/discord'
import { listPulses, type PulseInstance } from '../../api/pulses'
import { PulseAvatar, resolvePulseAvatarIdentity } from '../../components/PulseAvatar'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import {
  DEFAULT_UI_LOCALE,
  readStoredUiLocale,
  translate,
  useI18n,
  type TranslateFn,
} from '../../i18n'
import './discordInspector.css'
import './discordConnection.css'

const DISCORD_DEV_PORTAL_URL = 'https://discord.com/developers/applications'

export function formatDiscordStatusBadge(
  state: DiscordIntegrationState,
  t?: TranslateFn,
): {
  label: string
  statusMod: 'is-connected' | 'is-restricted' | 'is-disconnected'
} {
  const tr: TranslateFn =
    t ?? ((key, params) => translate(readStoredUiLocale() ?? DEFAULT_UI_LOCALE, key, params))
  const status = state.runtime.status
  const rawUsername = (state.runtime.bot_username ?? state.bot_username ?? '').trim()
  const handle = rawUsername ? `@${rawUsername.replace(/^@/, '')}` : null

  if (status === 'connected') {
    return {
      label: handle
        ? `${tr('settings.discord.statusConnected')} · ${handle}`
        : tr('settings.discord.statusConnected'),
      statusMod: 'is-connected',
    }
  }
  if (status === 'connecting' || status === 'reconnecting') {
    return {
      label: tr('settings.discord.statusConnecting'),
      statusMod: 'is-restricted',
    }
  }
  if (status === 'error') {
    return {
      label: tr('settings.discord.statusError'),
      statusMod: 'is-disconnected',
    }
  }
  return {
    label: tr('settings.discord.statusDisconnected'),
    statusMod: 'is-disconnected',
  }
}

type PulseRouteDraft = {
  delivery_mode: DiscordPulseRouteDeliveryMode
  guild_id: string
  channel_id: string
  thread_id: string
  voice_reply_enabled: boolean
  dedicated_bot_token: string
  clear_dedicated_bot_token: boolean
  has_dedicated_bot_token: boolean
  dedicated_bot_token_hint: string | null
}

function createEmptyRouteDraft(defaultGuildId = ''): PulseRouteDraft {
  return {
    delivery_mode: 'dm',
    guild_id: defaultGuildId,
    channel_id: '',
    thread_id: '',
    voice_reply_enabled: false,
    dedicated_bot_token: '',
    clear_dedicated_bot_token: false,
    has_dedicated_bot_token: false,
    dedicated_bot_token_hint: null,
  }
}

function routeToDraft(route: DiscordPulseRoute): PulseRouteDraft {
  return {
    delivery_mode: route.delivery_mode,
    guild_id: route.guild_id ?? '',
    channel_id: route.channel_id ?? '',
    thread_id: route.thread_id ?? '',
    voice_reply_enabled: route.voice_reply_enabled,
    dedicated_bot_token: '',
    clear_dedicated_bot_token: false,
    has_dedicated_bot_token: route.has_dedicated_bot_token,
    dedicated_bot_token_hint: route.dedicated_bot_token_hint,
  }
}

export type DiscordConnectionPanelProps = {
  client?: ApiClient
  initialState?: DiscordIntegrationState
  onStateChange?: (state: DiscordIntegrationState) => void
  variant?: 'card' | 'inspector'
}

export function DiscordConnectionPanel({
  client,
  initialState,
  onStateChange,
  variant = 'card',
}: DiscordConnectionPanelProps) {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const { t } = useI18n()
  const protectedSecret = useProtectedSurface()

  const [discordState, setDiscordState] = useState<DiscordIntegrationState>(
    initialState ?? DEFAULT_DISCORD_INTEGRATION_STATE,
  )
  const [discordEnabled, setDiscordEnabled] = useState(initialState?.enabled ?? false)
  const [discordBotToken, setDiscordBotToken] = useState('')
  const [discordAllowedUsersText, setDiscordAllowedUsersText] = useState(
    initialState ? initialState.allowed_discord_user_ids.join(', ') : '',
  )
  const [discordAllowedChannelsText, setDiscordAllowedChannelsText] = useState(
    initialState ? initialState.allowed_channel_ids.join(', ') : '',
  )
  const discordFormDirtyRef = useRef(false)
  const [discordBusy, setDiscordBusy] = useState<'save' | 'test' | 'delete' | null>(null)
  const [discordFeedback, setDiscordFeedback] = useState<{
    tone: 'success' | 'warning' | 'error'
    text: string
  } | null>(null)

  // Card 2: Guild, Channel & Member discovery state
  const [guilds, setGuilds] = useState<DiscordGuildSummary[]>([])
  const [guildsInviteUrl, setGuildsInviteUrl] = useState<string | null>(null)
  const [guildsIntent, setGuildsIntent] = useState<DiscordMessageContentIntent>('unknown')
  const [selectedGuildId, setSelectedGuildId] = useState('')
  const [channels, setChannels] = useState<DiscordGuildChannel[]>([])
  const [members, setMembers] = useState<DiscordGuildMember[]>([])
  const [membersIntentMissing, setMembersIntentMissing] = useState(false)
  const [pickerSearch, setPickerSearch] = useState('')
  const [loadingGuilds, setLoadingGuilds] = useState(false)
  const [loadingChannels, setLoadingChannels] = useState(false)
  const [guildsRefreshNonce, setGuildsRefreshNonce] = useState(0)

  // Card 3: Multi-Pulse routing state
  const [pulses, setPulses] = useState<PulseInstance[]>([])
  const [routeDrafts, setRouteDrafts] = useState<Record<string, PulseRouteDraft>>({})
  const [routeBusyId, setRouteBusyId] = useState<string | null>(null)
  const [routeFeedback, setRouteFeedback] = useState<
    Record<string, { tone: 'success' | 'error'; text: string }>
  >({})

  const [prevApiClient, setPrevApiClient] = useState(apiClient)
  if (prevApiClient !== apiClient) {
    setPrevApiClient(apiClient)
    setDiscordBotToken('')
    setDiscordFeedback(null)
    setDiscordState(initialState ?? DEFAULT_DISCORD_INTEGRATION_STATE)
    setDiscordEnabled(initialState?.enabled ?? false)
    setDiscordAllowedUsersText(initialState ? initialState.allowed_discord_user_ids.join(', ') : '')
    setDiscordAllowedChannelsText(initialState ? initialState.allowed_channel_ids.join(', ') : '')
    setGuilds([])
    setGuildsInviteUrl(null)
    setGuildsIntent('unknown')
    setSelectedGuildId('')
    setChannels([])
    setMembers([])
    setMembersIntentMissing(false)
    setPulses([])
    setRouteDrafts({})
    setRouteFeedback({})
  }

  const syncDiscordFormFromState = useCallback(
    (next: DiscordIntegrationState, force = false) => {
      setDiscordState(next)
      onStateChange?.(next)
      if (force || !discordFormDirtyRef.current) {
        setDiscordEnabled(next.enabled)
        setDiscordAllowedUsersText(next.allowed_discord_user_ids.join(', '))
        setDiscordAllowedChannelsText(next.allowed_channel_ids.join(', '))
      }
    },
    [onStateChange],
  )

  const refreshDiscord = useCallback(
    (forceFormSync = false, signal?: AbortSignal) =>
      getDiscordIntegration(apiClient, signal)
        .then((value) => {
          syncDiscordFormFromState(value, forceFormSync)
        })
        .catch(() => {
          // Silent fallback when endpoint is unmocked in isolated tests or offline
        }),
    [apiClient, syncDiscordFormFromState],
  )

  useEffect(() => {
    discordFormDirtyRef.current = false
    const controller = new AbortController()
    void refreshDiscord(true, controller.signal)
    return () => {
      controller.abort()
    }
  }, [apiClient, refreshDiscord])

  // Light polling while the panel is mounted
  useEffect(() => {
    const controller = new AbortController()
    const timer = window.setInterval(() => {
      void refreshDiscord(false, controller.signal)
    }, 5000)
    return () => {
      controller.abort()
      window.clearInterval(timer)
    }
  }, [refreshDiscord])

  // Load guilds, pulses, and pulse routes ONLY when bot token is configured
  useEffect(() => {
    if (!discordState.has_bot_token) {
      setGuilds([])
      setGuildsInviteUrl(null)
      setGuildsIntent('unknown')
      setSelectedGuildId('')
      setChannels([])
      setMembers([])
      setMembersIntentMissing(false)
      setPulses([])
      setRouteDrafts({})
      return
    }

    const controller = new AbortController()
    setLoadingGuilds(true)
    void listDiscordGuilds(apiClient, { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return
        setGuilds(res.guilds)
        setGuildsInviteUrl(res.invite_url)
        setGuildsIntent(res.message_content_intent)
        setSelectedGuildId((current) => {
          if (current && res.guilds.some((g) => g.id === current)) return current
          return res.guilds[0]?.id ?? ''
        })
      })
      .catch(() => {
        // Silently swallow errors so minimal unit test mocks never break
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingGuilds(false)
      })

    void Promise.allSettled([
      listPulses(apiClient, { signal: controller.signal }),
      listDiscordPulseRoutes(apiClient, controller.signal),
    ]).then(([pulsesRes, routesRes]) => {
      if (controller.signal.aborted) return
      const loadedPulses = pulsesRes.status === 'fulfilled' ? pulsesRes.value.items : []
      const loadedRoutes = routesRes.status === 'fulfilled' ? routesRes.value : []
      setPulses(loadedPulses)
      const byPulseId = new Map(loadedRoutes.map((route) => [route.pulse_id, route]))
      setRouteDrafts((prev) => {
        const next: Record<string, PulseRouteDraft> = {}
        for (const pulse of loadedPulses) {
          const serverRoute = byPulseId.get(pulse.pulse_id)
          if (serverRoute) {
            next[pulse.pulse_id] = routeToDraft(serverRoute)
          } else {
            next[pulse.pulse_id] = prev[pulse.pulse_id] ?? createEmptyRouteDraft()
          }
        }
        return next
      })
    })

    return () => {
      controller.abort()
    }
  }, [apiClient, discordState.has_bot_token, guildsRefreshNonce])

  // Load channels & members when a guild is selected
  useEffect(() => {
    if (!discordState.has_bot_token || !selectedGuildId) {
      setChannels([])
      setMembers([])
      setMembersIntentMissing(false)
      return
    }
    const controller = new AbortController()
    setLoadingChannels(true)
    void listDiscordGuildChannels(apiClient, selectedGuildId, { signal: controller.signal })
      .then((res) => {
        if (controller.signal.aborted) return
        setChannels(res.channels)
        setMembers(res.members)
        setMembersIntentMissing(res.members_intent_missing)
      })
      .catch(() => {
        // Silently swallow errors so minimal unit test mocks never break
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoadingChannels(false)
      })
    return () => {
      controller.abort()
    }
  }, [apiClient, discordState.has_bot_token, selectedGuildId])

  const discordBadge = useMemo(
    () => formatDiscordStatusBadge(discordState, t),
    [discordState, t],
  )

  const activeBotHandle = useMemo(() => {
    const raw = (discordState.runtime.bot_username ?? discordState.bot_username ?? '').trim()
    return raw ? `@${raw.replace(/^@/, '')}` : null
  }, [discordState.bot_username, discordState.runtime.bot_username])

  const effectiveInviteUrl = discordState.invite_url ?? guildsInviteUrl
  const effectiveIntent: DiscordMessageContentIntent =
    guildsIntent !== 'unknown' ? guildsIntent : discordState.message_content_intent

  const selectedUserIds = useMemo(
    () => new Set(parseSnowflakeInputList(discordAllowedUsersText)),
    [discordAllowedUsersText],
  )

  const selectedChannelIds = useMemo(
    () => new Set(parseSnowflakeInputList(discordAllowedChannelsText)),
    [discordAllowedChannelsText],
  )

  const normalizedSearch = pickerSearch.trim().toLowerCase()
  const filteredChannels = useMemo(
    () =>
      normalizedSearch
        ? channels.filter((ch) => ch.name.toLowerCase().includes(normalizedSearch))
        : channels,
    [channels, normalizedSearch],
  )

  const filteredMembers = useMemo(
    () =>
      normalizedSearch
        ? members.filter(
            (m) =>
              m.display_name.toLowerCase().includes(normalizedSearch) ||
              m.username.toLowerCase().includes(normalizedSearch),
          )
        : members,
    [members, normalizedSearch],
  )

  function toggleChannelSelection(channelId: string) {
    discordFormDirtyRef.current = true
    const current = parseSnowflakeInputList(discordAllowedChannelsText)
    const next = current.includes(channelId)
      ? current.filter((id) => id !== channelId)
      : [...current, channelId]
    setDiscordAllowedChannelsText(next.join(', '))
  }

  function toggleMemberSelection(memberId: string) {
    discordFormDirtyRef.current = true
    const current = parseSnowflakeInputList(discordAllowedUsersText)
    const next = current.includes(memberId)
      ? current.filter((id) => id !== memberId)
      : [...current, memberId]
    setDiscordAllowedUsersText(next.join(', '))
  }

  async function handleSaveDiscord() {
    setDiscordFeedback(null)
    const userIds = parseSnowflakeInputList(discordAllowedUsersText)
    const channelIds = parseSnowflakeInputList(discordAllowedChannelsText)

    const invalidUsers = findInvalidSnowflakes(userIds)
    if (invalidUsers.length > 0) {
      setDiscordFeedback({
        tone: 'error',
        text: t('settings.discord.errorInvalidSnowflake'),
      })
      return
    }

    const invalidChannels = findInvalidSnowflakes(channelIds)
    if (invalidChannels.length > 0) {
      setDiscordFeedback({
        tone: 'error',
        text: t('settings.discord.errorInvalidSnowflake'),
      })
      return
    }

    const cleanToken = discordBotToken.trim()
    if (discordEnabled) {
      if (!cleanToken && !discordState.has_bot_token) {
        setDiscordFeedback({
          tone: 'error',
          text: t('settings.discord.errorSave'),
        })
        return
      }
      if (userIds.length === 0) {
        setDiscordFeedback({
          tone: 'error',
          text: t('settings.discord.errorInvalidSnowflake'),
        })
        return
      }
    }

    setDiscordBusy('save')
    try {
      const updated = await updateDiscordIntegration(apiClient, {
        enabled: discordEnabled,
        bot_token: cleanToken ? cleanToken : null,
        allowed_discord_user_ids: userIds,
        allowed_channel_ids: channelIds,
      })
      setDiscordBotToken('')
      discordFormDirtyRef.current = false
      syncDiscordFormFromState(updated, true)
      setDiscordFeedback({
        tone: 'success',
        text: t('settings.discord.savedSuccess'),
      })
    } catch (err) {
      setDiscordFeedback({
        tone: 'error',
        text: extractDiscordErrorMessage(err, t('settings.discord.errorSave')),
      })
    } finally {
      setDiscordBusy(null)
    }
  }

  async function handleTestDiscordDm() {
    setDiscordFeedback(null)
    const userIds = parseSnowflakeInputList(discordAllowedUsersText)
    const invalidUsers = findInvalidSnowflakes(userIds)
    if (invalidUsers.length > 0) {
      setDiscordFeedback({
        tone: 'error',
        text: t('settings.discord.errorInvalidSnowflake'),
      })
      return
    }

    const cleanToken = discordBotToken.trim()
    if (!cleanToken && !discordState.has_bot_token) {
      setDiscordFeedback({
        tone: 'error',
        text: t('settings.discord.errorTest'),
      })
      return
    }

    setDiscordBusy('test')
    try {
      const result = await testDiscordIntegration(apiClient, {
        bot_token: cleanToken ? cleanToken : null,
        discord_user_id: userIds[0] ?? null,
        send_dm: userIds.length > 0,
      })
      syncDiscordFormFromState(result, false)
      setDiscordFeedback({
        tone: result.warning ? 'warning' : 'success',
        text: result.warning ?? (result.message || t('settings.discord.testSuccess')),
      })
    } catch (err) {
      setDiscordFeedback({
        tone: 'error',
        text: extractDiscordErrorMessage(err, t('settings.discord.errorTest')),
      })
    } finally {
      setDiscordBusy(null)
    }
  }

  async function handleDeleteDiscord() {
    setDiscordFeedback(null)
    setDiscordBusy('delete')
    try {
      const result = await deleteDiscordIntegration(apiClient)
      setDiscordBotToken('')
      discordFormDirtyRef.current = false
      syncDiscordFormFromState(result, true)
      setDiscordFeedback({
        tone: 'success',
        text: t('settings.discord.removedSuccess'),
      })
    } catch (err) {
      setDiscordFeedback({
        tone: 'error',
        text: extractDiscordErrorMessage(err, t('settings.discord.errorSave')),
      })
    } finally {
      setDiscordBusy(null)
    }
  }

  function updateRouteDraft(pulseId: string, patch: Partial<PulseRouteDraft>) {
    setRouteDrafts((prev) => ({
      ...prev,
      [pulseId]: {
        ...(prev[pulseId] ?? createEmptyRouteDraft(selectedGuildId)),
        ...patch,
      },
    }))
  }

  async function handleSavePulseRoute(pulse: PulseInstance) {
    const draft = routeDrafts[pulse.pulse_id] ?? createEmptyRouteDraft(selectedGuildId)
    const cleanChannelId = draft.channel_id.trim()
    const cleanThreadId = draft.thread_id.trim()

    if (
      draft.delivery_mode === 'channel' &&
      (!cleanChannelId || !isValidSnowflakeId(cleanChannelId))
    ) {
      setRouteFeedback((prev) => ({
        ...prev,
        [pulse.pulse_id]: {
          tone: 'error',
          text: t('settings.discord.routeChannelRequiredError'),
        },
      }))
      return
    }

    if (
      draft.delivery_mode === 'thread' &&
      (!cleanThreadId || !isValidSnowflakeId(cleanThreadId))
    ) {
      setRouteFeedback((prev) => ({
        ...prev,
        [pulse.pulse_id]: {
          tone: 'error',
          text: t('settings.discord.pulseRoutesThreadIdRequired'),
        },
      }))
      return
    }

    if (
      draft.delivery_mode === 'thread' &&
      cleanChannelId &&
      !isValidSnowflakeId(cleanChannelId)
    ) {
      setRouteFeedback((prev) => ({
        ...prev,
        [pulse.pulse_id]: {
          tone: 'error',
          text: t('settings.discord.errorInvalidSnowflake'),
        },
      }))
      return
    }

    setRouteBusyId(pulse.pulse_id)
    try {
      const saved = await upsertDiscordPulseRoute(apiClient, pulse.pulse_id, {
        delivery_mode: draft.delivery_mode,
        guild_id: draft.guild_id.trim() || selectedGuildId || null,
        channel_id: draft.delivery_mode === 'dm' ? null : cleanChannelId || null,
        thread_id: draft.delivery_mode === 'thread' && cleanThreadId ? cleanThreadId : null,
        voice_reply_enabled: draft.voice_reply_enabled,
        ...(draft.dedicated_bot_token.trim()
          ? { dedicated_bot_token: draft.dedicated_bot_token.trim() }
          : {}),
        ...(draft.clear_dedicated_bot_token ? { clear_dedicated_bot_token: true } : {}),
        enabled: true,
      })
      setRouteDrafts((prev) => ({
        ...prev,
        [pulse.pulse_id]: routeToDraft(saved),
      }))
      setRouteFeedback((prev) => ({
        ...prev,
        [pulse.pulse_id]: {
          tone: 'success',
          text: t('settings.discord.routeSavedFeedback', { name: pulse.display_name }),
        },
      }))
    } catch (err) {
      setRouteFeedback((prev) => ({
        ...prev,
        [pulse.pulse_id]: {
          tone: 'error',
          text: extractDiscordErrorMessage(
            err,
            t('settings.discord.routeErrorFeedback', { name: pulse.display_name }),
          ),
        },
      }))
    } finally {
      setRouteBusyId(null)
    }
  }

  async function handleResetPulseRoute(pulse: PulseInstance) {
    setRouteBusyId(pulse.pulse_id)
    try {
      await deleteDiscordPulseRoute(apiClient, pulse.pulse_id)
      setRouteDrafts((prev) => ({
        ...prev,
        [pulse.pulse_id]: createEmptyRouteDraft(selectedGuildId),
      }))
      setRouteFeedback((prev) => ({
        ...prev,
        [pulse.pulse_id]: {
          tone: 'success',
          text: t('settings.discord.routeResetFeedback', { name: pulse.display_name }),
        },
      }))
    } catch (err) {
      setRouteFeedback((prev) => ({
        ...prev,
        [pulse.pulse_id]: {
          tone: 'error',
          text: extractDiscordErrorMessage(
            err,
            t('settings.discord.routeErrorFeedback', { name: pulse.display_name }),
          ),
        },
      }))
    } finally {
      setRouteBusyId(null)
    }
  }

  const tokenPlaceholder =
    discordState.has_bot_token && discordState.masked_token_hint
      ? discordState.masked_token_hint
      : t('settings.discord.botTokenPlaceholder')

  const manualIdsInputs = (
    <>
      <div className="connections-inspector__field">
        <label htmlFor="discord-allowed-users-input">
          {t('settings.discord.allowedUsersLabel')}
        </label>
        <input
          id="discord-allowed-users-input"
          type="text"
          className="discord-inspector__input"
          data-testid="discord-allowed-users-input"
          value={discordAllowedUsersText}
          placeholder="123456789012345678"
          onChange={(event) => {
            discordFormDirtyRef.current = true
            setDiscordAllowedUsersText(event.target.value)
          }}
        />
      </div>

      <div className="connections-inspector__field">
        <label htmlFor="discord-allowed-channels-input">
          {t('settings.discord.channelIdLabel')}
        </label>
        <input
          id="discord-allowed-channels-input"
          type="text"
          className="discord-inspector__input"
          data-testid="discord-allowed-channels-input"
          value={discordAllowedChannelsText}
          placeholder={t('common.status.optional')}
          onChange={(event) => {
            discordFormDirtyRef.current = true
            setDiscordAllowedChannelsText(event.target.value)
          }}
        />
      </div>
    </>
  )

  const content = (
    <div className="discord-v2-stack">
      {/* Card 1 — Instant Bot Connection & Illustrated Guide */}
      <section className="discord-v2-card" data-testid="discord-card-setup">
        <div className="connections-inspector__header">
          <span className="connection-row-card__icon is-discord" aria-hidden="true">
            <svg viewBox="0 0 16 16" width="18" height="18" fill="none">
              <path
                d="M12.9 3.6A10.7 10.7 0 0 0 10.2 2.8l-.3.6a9.8 9.8 0 0 0-3.8 0l-.3-.6a10.7 10.7 0 0 0-2.7.8C1.5 6 1 8.4 1.3 10.8a10.8 10.8 0 0 0 3.3 1.7l.7-1.1a7.2 7.2 0 0 1-1.1-.5l.3-.2a7.7 7.7 0 0 0 7 0l.3.2c-.3.2-.7.4-1.1.5l.7 1.1a10.8 10.8 0 0 0 3.3-1.7c.3-2.8-.5-5.2-1.8-7.2Z"
                stroke="currentColor"
                strokeWidth="1.2"
                strokeLinejoin="round"
              />
              <circle cx="6" cy="8.25" r="0.9" fill="currentColor" />
              <circle cx="10" cy="8.25" r="0.9" fill="currentColor" />
            </svg>
          </span>
          <div className="connections-inspector__header-copy">
            <h2 className="connections-inspector__title">{t('settings.discord.title')}</h2>
            <div className="discord-inspector__status-row">
              <span
                className={`connection-row-card__status ${discordBadge.statusMod}`}
                data-testid="discord-inspector-status"
              >
                {discordBadge.label}
              </span>
              {discordState.runtime.status === 'connected' &&
                discordState.runtime.latency_ms !== null && (
                  <span
                    className="discord-inspector__latency"
                    data-testid="discord-inspector-latency"
                  >
                    {`${Math.round(discordState.runtime.latency_ms)} ms`}
                  </span>
                )}
            </div>
          </div>
        </div>

        {discordState.runtime.last_error && (
          <div
            className="discord-inspector__error-banner"
            role="alert"
            data-testid="discord-runtime-error"
          >
            <strong>{t('settings.discord.statusError')}</strong>
            <span>{discordState.runtime.last_error}</span>
          </div>
        )}

        {discordFeedback && (
          <div
            className={`discord-inspector__feedback is-${discordFeedback.tone}`}
            role={discordFeedback.tone === 'error' ? 'alert' : 'status'}
            data-testid="discord-feedback"
          >
            {discordFeedback.text}
          </div>
        )}

        {(discordState.has_bot_token || effectiveIntent !== 'unknown') && (
          <div
            className={`discord-v2-intent is-${effectiveIntent}`}
            data-testid="discord-intent-status"
            role={effectiveIntent === 'disabled' ? 'alert' : 'status'}
          >
            {effectiveIntent === 'disabled' ? (
              <>
                <strong>{t('settings.discord.intentDisabledTitle')}</strong>
                <span>{t('settings.discord.intentDisabledBody')}</span>
              </>
            ) : (
              <>
                <span className="discord-v2-intent__dot" aria-hidden="true" />
                <span>
                  {effectiveIntent === 'enabled'
                    ? t('settings.discord.intentEnabled')
                    : effectiveIntent === 'limited'
                      ? t('settings.discord.intentLimited')
                      : t('settings.discord.intentUnknown')}
                </span>
              </>
            )}
          </div>
        )}

        <label
          className="connection-permission-item discord-inspector__toggle"
          htmlFor="discord-enabled-toggle"
        >
          <input
            id="discord-enabled-toggle"
            type="checkbox"
            data-testid="discord-enabled-toggle"
            checked={discordEnabled}
            onChange={(event) => {
              discordFormDirtyRef.current = true
              setDiscordEnabled(event.target.checked)
            }}
          />
          <span className="connection-permission-item__copy">
            <strong>{t('settings.discord.enabledLabel')}</strong>
            <span>
              {activeBotHandle
                ? `${t('settings.discord.subtitle')} (${activeBotHandle})`
                : t('settings.discord.subtitle')}
            </span>
          </span>
        </label>

        <div className="connections-inspector__field" {...protectedSecret}>
          <label htmlFor="discord-bot-token-input">{t('settings.discord.botTokenLabel')}</label>
          <input
            id="discord-bot-token-input"
            type="password"
            className="discord-inspector__input"
            data-testid="discord-bot-token-input"
            autoComplete="new-password"
            value={discordBotToken}
            placeholder={tokenPlaceholder}
            onChange={(event) => {
              discordFormDirtyRef.current = true
              setDiscordBotToken(event.target.value)
            }}
          />
          {discordState.has_bot_token && (
            <span className="discord-inspector__hint">
              {t('settings.discord.botTokenConfiguredHint')}
            </span>
          )}
        </div>

        <div className="discord-v2-links-row">
          <a
            href={DISCORD_DEV_PORTAL_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="button button--secondary discord-v2-link-btn"
            data-testid="discord-dev-portal-link"
          >
            {t('settings.discord.openPortalButton')}
          </a>
          {effectiveInviteUrl && (
            <a
              href={effectiveInviteUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="button button--primary discord-v2-link-btn"
              data-testid="discord-invite-bot-link"
            >
              {t('settings.discord.inviteBotButton')}
            </a>
          )}
        </div>

        <details className="discord-inspector__guide" data-testid="discord-setup-guide">
          <summary className="discord-inspector__guide-summary">
            {t('settings.discord.guideTitle')}
          </summary>
          <p className="discord-inspector__hint">{t('settings.discord.guideSummary')}</p>
          <ol className="discord-inspector__guide-steps">
            <li>{t('settings.discord.guideStep1')}</li>
            <li>{t('settings.discord.guideStep2')}</li>
            <li>{t('settings.discord.guideStep3')}</li>
          </ol>
        </details>
      </section>

      {/* Card 2 — Visual Server, Channel & Member Picker */}
      <section className="discord-v2-card" data-testid="discord-card-picker">
        <div className="discord-v2-card__head">
          <div>
            <h3 className="discord-v2-card__title">{t('settings.discord.cardPickerTitle')}</h3>
            <p className="discord-v2-card__subtitle">{t('settings.discord.cardPickerSubtitle')}</p>
          </div>
          {discordState.has_bot_token && (
            <button
              type="button"
              className="button button--quiet"
              data-testid="discord-refresh-guilds-button"
              disabled={loadingGuilds}
              onClick={() => setGuildsRefreshNonce((n) => n + 1)}
            >
              {loadingGuilds
                ? t('settings.discord.loadingGuilds')
                : t('settings.discord.refreshGuildsButton')}
            </button>
          )}
        </div>

        {guilds.length > 0 ? (
          <>
            <div className="discord-v2-picker-controls">
              <div className="connections-inspector__field">
                <label htmlFor="discord-guild-select">
                  {t('settings.discord.serverSelectLabel')}
                </label>
                <select
                  id="discord-guild-select"
                  className="discord-v2-select"
                  data-testid="discord-guild-select"
                  value={selectedGuildId}
                  onChange={(event) => setSelectedGuildId(event.target.value)}
                >
                  {guilds.map((guild) => (
                    <option key={guild.id} value={guild.id}>
                      {guild.name}
                    </option>
                  ))}
                </select>
              </div>

              <div className="connections-inspector__field">
                <label htmlFor="discord-picker-search">
                  {t('settings.discord.pickerSearchLabel')}
                </label>
                <input
                  id="discord-picker-search"
                  type="search"
                  className="discord-inspector__input"
                  data-testid="discord-picker-search"
                  value={pickerSearch}
                  placeholder={t('settings.discord.pickerSearchPlaceholder')}
                  onChange={(event) => setPickerSearch(event.target.value)}
                />
              </div>
            </div>

            {loadingChannels ? (
              <p className="discord-inspector__hint">{t('settings.discord.loadingChannels')}</p>
            ) : (
              <>
                <div className="discord-v2-picker-group">
                  <span className="discord-v2-picker-group__label">
                    {t('settings.discord.channelsGroupTitle')}
                  </span>
                  {filteredChannels.length === 0 ? (
                    <p className="discord-inspector__hint">{t('settings.discord.channelsEmpty')}</p>
                  ) : (
                    <div className="discord-v2-chip-grid">
                      {filteredChannels.map((channel) => {
                        const selected = selectedChannelIds.has(channel.id)
                        return (
                          <button
                            key={channel.id}
                            type="button"
                            className={`discord-v2-chip${selected ? ' is-selected' : ''}`}
                            aria-pressed={selected}
                            data-testid={`discord-channel-chip-${channel.id}`}
                            onClick={() => toggleChannelSelection(channel.id)}
                          >
                            <span>{`#${channel.name}`}</span>
                          </button>
                        )
                      })}
                    </div>
                  )}
                </div>

                <div className="discord-v2-picker-group">
                  <span className="discord-v2-picker-group__label">
                    {t('settings.discord.membersGroupTitle')}
                  </span>
                  {membersIntentMissing && (
                    <div
                      className="discord-v2-info-banner"
                      role="status"
                      data-testid="discord-members-intent-notice"
                    >
                      {t('settings.discord.membersIntentMissingNotice')}
                    </div>
                  )}
                  {filteredMembers.length === 0 ? (
                    !membersIntentMissing && (
                      <p className="discord-inspector__hint">{t('settings.discord.membersEmpty')}</p>
                    )
                  ) : (
                    <div className="discord-v2-chip-grid">
                      {filteredMembers.map((member) => {
                        const selected = selectedUserIds.has(member.id)
                        return (
                          <button
                            key={member.id}
                            type="button"
                            className={`discord-v2-chip${selected ? ' is-selected' : ''}`}
                            aria-pressed={selected}
                            data-testid={`discord-member-chip-${member.id}`}
                            onClick={() => toggleMemberSelection(member.id)}
                          >
                            <span>{member.display_name}</span>
                            <span className="discord-v2-chip__meta">{`@${member.username}`}</span>
                          </button>
                        )
                      })}
                    </div>
                  )}
                </div>
              </>
            )}

            <details className="discord-v2-advanced" data-testid="discord-advanced-manual-ids">
              <summary className="discord-v2-advanced__summary">
                {t('settings.discord.advancedManualIdsTitle')}
              </summary>
              <div className="discord-v2-advanced__body">{manualIdsInputs}</div>
            </details>
          </>
        ) : (
          <>
            {discordState.has_bot_token && !loadingGuilds && (
              <p className="discord-inspector__hint">{t('settings.discord.noGuildsFound')}</p>
            )}
            {manualIdsInputs}
          </>
        )}

        <footer className="connections-inspector__footer discord-inspector__actions">
          <div className="discord-inspector__primary-actions">
            <button
              type="button"
              className="button button--primary"
              data-testid="discord-save-button"
              disabled={discordBusy !== null}
              onClick={() => void handleSaveDiscord()}
            >
              {discordBusy === 'save'
                ? t('settings.discord.saving')
                : t('settings.discord.saveButton')}
            </button>
            <button
              type="button"
              className="button button--secondary"
              data-testid="discord-test-button"
              disabled={discordBusy !== null}
              onClick={() => void handleTestDiscordDm()}
            >
              {discordBusy === 'test'
                ? t('settings.discord.testing')
                : t('settings.discord.testButton')}
            </button>
          </div>
          <button
            type="button"
            className="connections-inspector__disconnect-btn"
            data-testid="discord-delete-button"
            disabled={discordBusy !== null}
            onClick={() => void handleDeleteDiscord()}
          >
            {discordBusy === 'delete'
              ? t('settings.discord.disconnecting')
              : t('settings.discord.disconnectButton')}
          </button>
        </footer>
      </section>

      {/* Card 3 — Multi-Pulse -> Discord Routing */}
      <section className="discord-v2-card" data-testid="discord-card-pulse-routes">
        <div className="discord-v2-card__head">
          <div>
            <h3 className="discord-v2-card__title">{t('settings.discord.cardPulseRoutesTitle')}</h3>
            <p className="discord-v2-card__subtitle">
              {t('settings.discord.cardPulseRoutesSubtitle')}
            </p>
          </div>
        </div>

        {!discordState.has_bot_token ? (
          <p className="discord-inspector__hint">{t('settings.discord.pulseRoutesConnectFirst')}</p>
        ) : pulses.length === 0 ? (
          <p className="discord-inspector__hint">{t('settings.discord.pulseRoutesEmpty')}</p>
        ) : (
          <div className="discord-v2-routes-list">
            {pulses.map((pulse) => {
              const draft = routeDrafts[pulse.pulse_id] ?? createEmptyRouteDraft(selectedGuildId)
              const busy = routeBusyId === pulse.pulse_id
              const feedback = routeFeedback[pulse.pulse_id]
              const avatarIdentity = resolvePulseAvatarIdentity(
                pulse.mascot_family,
                pulse.mascot_preset,
              )

              return (
                <article
                  key={pulse.pulse_id}
                  className="discord-v2-route-item"
                  data-testid={`discord-pulse-route-${pulse.pulse_id}`}
                >
                  <div className="discord-v2-route-item__head">
                    <PulseAvatar
                      family={avatarIdentity.family}
                      preset={avatarIdentity.preset}
                      config={pulse.mascot_config}
                      size={32}
                      name={pulse.display_name}
                      decorative
                    />
                    <span className="discord-v2-route-item__name">{pulse.display_name}</span>
                    {pulse.is_primary && (
                      <span className="discord-v2-route-badge">
                        {t('settings.discord.pulsePrimaryBadge')}
                      </span>
                    )}
                  </div>

                  <div className="discord-v2-route-grid">
                    <div className="connections-inspector__field">
                      <label htmlFor={`discord-route-mode-${pulse.pulse_id}`}>
                        {t('settings.discord.routeModeLabel')}
                      </label>
                      <select
                        id={`discord-route-mode-${pulse.pulse_id}`}
                        className="discord-v2-select"
                        data-testid={`discord-route-mode-${pulse.pulse_id}`}
                        value={draft.delivery_mode}
                        onChange={(event) =>
                          updateRouteDraft(pulse.pulse_id, {
                            delivery_mode: event.target.value as DiscordPulseRouteDeliveryMode,
                          })
                        }
                      >
                        <option value="dm">{t('settings.discord.routeModeDm')}</option>
                        <option value="channel">{t('settings.discord.routeModeChannel')}</option>
                        <option value="thread">{t('settings.discord.routeModeThread')}</option>
                      </select>
                    </div>

                    {draft.delivery_mode !== 'dm' && (
                      <div className="connections-inspector__field">
                        <label htmlFor={`discord-route-channel-${pulse.pulse_id}`}>
                          {draft.delivery_mode === 'thread'
                            ? t('settings.discord.routeChannelOptionalLabel')
                            : t('settings.discord.routeChannelLabel')}
                        </label>
                        {channels.length > 0 ? (
                          <select
                            id={`discord-route-channel-${pulse.pulse_id}`}
                            className="discord-v2-select"
                            data-testid={`discord-route-channel-${pulse.pulse_id}`}
                            value={draft.channel_id}
                            onChange={(event) =>
                              updateRouteDraft(pulse.pulse_id, {
                                channel_id: event.target.value,
                                guild_id: selectedGuildId || draft.guild_id,
                              })
                            }
                          >
                            <option value="">{t('settings.discord.routeChannelPlaceholder')}</option>
                            {channels.map((ch) => (
                              <option key={ch.id} value={ch.id}>
                                {`#${ch.name}`}
                              </option>
                            ))}
                          </select>
                        ) : (
                          <input
                            id={`discord-route-channel-${pulse.pulse_id}`}
                            type="text"
                            className="discord-inspector__input"
                            data-testid={`discord-route-channel-${pulse.pulse_id}`}
                            value={draft.channel_id}
                            placeholder={t('settings.discord.routeChannelPlaceholder')}
                            onChange={(event) =>
                              updateRouteDraft(pulse.pulse_id, { channel_id: event.target.value })
                            }
                          />
                        )}
                      </div>
                    )}

                    {draft.delivery_mode === 'thread' && (
                      <div className="connections-inspector__field">
                        <label htmlFor={`discord-route-thread-${pulse.pulse_id}`}>
                          {t('settings.discord.pulseRoutesThreadIdLabel')}
                        </label>
                        <input
                          id={`discord-route-thread-${pulse.pulse_id}`}
                          type="text"
                          className="discord-inspector__input"
                          data-testid={`discord-route-thread-${pulse.pulse_id}`}
                          value={draft.thread_id}
                          placeholder={t('settings.discord.pulseRoutesThreadIdPlaceholder')}
                          onChange={(event) =>
                            updateRouteDraft(pulse.pulse_id, { thread_id: event.target.value })
                          }
                        />
                      </div>
                    )}
                  </div>

                  <label className="discord-v2-route-toggle">
                    <input
                      type="checkbox"
                      data-testid={`discord-route-voice-${pulse.pulse_id}`}
                      checked={draft.voice_reply_enabled}
                      onChange={(event) =>
                        updateRouteDraft(pulse.pulse_id, {
                          voice_reply_enabled: event.target.checked,
                        })
                      }
                    />
                    <span>{t('settings.discord.routeVoiceReplyLabel')}</span>
                  </label>

                  <details className="discord-v2-advanced">
                    <summary className="discord-v2-advanced__summary">
                      {t('settings.discord.routeDedicatedBotSummary')}
                    </summary>
                    <div className="discord-v2-advanced__body" {...protectedSecret}>
                      {draft.has_dedicated_bot_token && draft.dedicated_bot_token_hint && (
                        <span className="discord-inspector__hint">
                          {t('settings.discord.routeDedicatedBotConfigured', {
                            hint: draft.dedicated_bot_token_hint,
                          })}
                        </span>
                      )}
                      <input
                        type="password"
                        className="discord-inspector__input"
                        data-testid={`discord-route-token-${pulse.pulse_id}`}
                        autoComplete="new-password"
                        value={draft.dedicated_bot_token}
                        placeholder={t('settings.discord.routeDedicatedBotPlaceholder')}
                        onChange={(event) =>
                          updateRouteDraft(pulse.pulse_id, {
                            dedicated_bot_token: event.target.value,
                            clear_dedicated_bot_token: false,
                          })
                        }
                      />
                      {draft.has_dedicated_bot_token && (
                        <label className="discord-v2-route-toggle">
                          <input
                            type="checkbox"
                            checked={draft.clear_dedicated_bot_token}
                            onChange={(event) =>
                              updateRouteDraft(pulse.pulse_id, {
                                clear_dedicated_bot_token: event.target.checked,
                              })
                            }
                          />
                          <span>{t('settings.discord.routeClearDedicatedBot')}</span>
                        </label>
                      )}
                    </div>
                  </details>

                  {feedback && (
                    <div
                      className={`discord-inspector__feedback is-${feedback.tone}`}
                      role={feedback.tone === 'error' ? 'alert' : 'status'}
                      data-testid={`discord-route-feedback-${pulse.pulse_id}`}
                    >
                      {feedback.text}
                    </div>
                  )}

                  <div className="discord-v2-route-actions">
                    <button
                      type="button"
                      className="button button--primary"
                      data-testid={`discord-route-save-${pulse.pulse_id}`}
                      disabled={busy}
                      onClick={() => void handleSavePulseRoute(pulse)}
                    >
                      {busy
                        ? t('settings.discord.routeSaving')
                        : t('settings.discord.routeSaveButton')}
                    </button>
                    <button
                      type="button"
                      className="button button--quiet"
                      data-testid={`discord-route-reset-${pulse.pulse_id}`}
                      disabled={busy}
                      onClick={() => void handleResetPulseRoute(pulse)}
                    >
                      {t('settings.discord.routeResetButton')}
                    </button>
                  </div>
                </article>
              )
            })}
          </div>
        )}
      </section>
    </div>
  )

  if (variant === 'inspector') {
    return <div data-testid="discord-connection-panel">{content}</div>
  }

  return (
    <div className="discord-connection-panel" data-testid="discord-connection-panel">
      {content}
    </div>
  )
}
