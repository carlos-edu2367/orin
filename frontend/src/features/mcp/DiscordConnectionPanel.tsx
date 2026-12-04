import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { ApiClient, createBrowserApiClient } from '../../api/client'
import {
  DEFAULT_DISCORD_INTEGRATION_STATE,
  deleteDiscordIntegration,
  extractDiscordErrorMessage,
  findInvalidSnowflakes,
  getDiscordIntegration,
  parseSnowflakeInputList,
  testDiscordIntegration,
  updateDiscordIntegration,
  type DiscordIntegrationState,
} from '../../api/discord'
import {
  DEFAULT_UI_LOCALE,
  readStoredUiLocale,
  translate,
  useI18n,
  type TranslateFn,
} from '../../i18n'
import './discordInspector.css'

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

  const [prevApiClient, setPrevApiClient] = useState(apiClient)
  if (prevApiClient !== apiClient) {
    setPrevApiClient(apiClient)
    setDiscordBotToken('')
    setDiscordFeedback(null)
    setDiscordState(initialState ?? DEFAULT_DISCORD_INTEGRATION_STATE)
    setDiscordEnabled(initialState?.enabled ?? false)
    setDiscordAllowedUsersText(initialState ? initialState.allowed_discord_user_ids.join(', ') : '')
    setDiscordAllowedChannelsText(initialState ? initialState.allowed_channel_ids.join(', ') : '')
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

  const discordBadge = useMemo(
    () => formatDiscordStatusBadge(discordState, t),
    [discordState, t],
  )

  const activeBotHandle = useMemo(() => {
    const raw = (discordState.runtime.bot_username ?? discordState.bot_username ?? '').trim()
    return raw ? `@${raw.replace(/^@/, '')}` : null
  }, [discordState.bot_username, discordState.runtime.bot_username])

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
        send_dm: true,
      })
      syncDiscordFormFromState(result, false)
      if (result.warning) {
        setDiscordFeedback({
          tone: 'warning',
          text: result.warning,
        })
      } else {
        setDiscordFeedback({
          tone: 'success',
          text: result.message || t('settings.discord.testSuccess'),
        })
      }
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
      const resetState = await deleteDiscordIntegration(apiClient)
      setDiscordBotToken('')
      discordFormDirtyRef.current = false
      syncDiscordFormFromState(resetState, true)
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

  const tokenPlaceholder = discordState.has_bot_token
    ? discordState.masked_token_hint
      ? `${t('settings.discord.botTokenConfiguredHint')} (${discordState.masked_token_hint})`
      : t('settings.discord.botTokenConfiguredHint')
    : t('settings.discord.botTokenPlaceholder')

  const content = (
    <>
      <div className="connections-inspector__header">
        <span className="connection-row-card__icon is-discord" aria-hidden="true">
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
            <path
              d="M3 4.5C4.5 3.5 6.2 3.25 8 3.25C9.8 3.25 11.5 3.5 13 4.5L13.75 11C12.4 12 10.9 12.5 9.75 12.75L9 11.5C9.7 11.35 10.35 11.1 10.95 10.75M5.05 10.75C5.65 11.1 6.3 11.35 7 11.5L6.25 12.75C5.1 12.5 3.6 12 2.25 11L3 4.5Z"
              stroke="currentColor"
              strokeWidth="1.25"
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

      <div className="connections-inspector__field">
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

      <details className="discord-inspector__guide" data-testid="discord-setup-guide">
        <summary className="discord-inspector__guide-summary">
          {t('settings.discord.guideTitle')}
        </summary>
        <p className="discord-inspector__hint">{t('settings.discord.guideSummary')}</p>
      </details>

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
    </>
  )

  if (variant === 'inspector') {
    return <div data-testid="discord-connection-panel">{content}</div>
  }

  return (
    <div
      className="connections-inspector orin-glass-card discord-connection-panel"
      data-testid="discord-connection-panel"
    >
      {content}
    </div>
  )
}
