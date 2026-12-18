import type { ProviderModel, ProviderName, SelectionProvider } from '../../../api/providers'
import { ModelPicker } from '../../../components/ModelPicker'
import {
  PulseAvatar,
  resolvePulseAvatarIdentity,
  type PulseAvatarFamily,
  type PulseSemanticState,
} from '../../../components/PulseAvatar'
import { useI18n } from '../../../i18n'
import type { ContextUsage } from '../activityTypes'
import type { ChatHeaderMode } from './ChatHeaderLeft'

export type ChatHeaderCenterPillProps = {
  conversationMode: ChatHeaderMode
  pulseName?: string | null
  pulseMascotFamily?: PulseAvatarFamily
  pulseMascotPreset?: string
  pulseMascotConfig?: Record<string, unknown> | null
  pulseAvatarState?: PulseSemanticState
  pulseAvatarLayoutId?: string
  provider?: SelectionProvider | null
  providers: ProviderName[]
  onProviderChange: (provider: SelectionProvider) => void
  models: ProviderModel[]
  modelId: string
  onModelChange: (modelId: string) => void
  onSelectAuto?: () => void
  sharedPoolReady?: boolean
  loading?: boolean
  failed?: boolean
  disabled?: boolean
  openSignal?: number
  contextUsage?: ContextUsage | null
  conversationMetaLabel?: string | null
  hidePulseIdentity?: boolean
}

const ARC_RADIUS = 5
const ARC_CIRCUMFERENCE = 2 * Math.PI * ARC_RADIUS

export function ChatHeaderCenterPill({
  conversationMode,
  pulseName,
  pulseMascotFamily,
  pulseMascotPreset,
  pulseMascotConfig,
  pulseAvatarState,
  pulseAvatarLayoutId,
  provider,
  providers,
  onProviderChange,
  models,
  modelId,
  onModelChange,
  onSelectAuto,
  sharedPoolReady,
  loading,
  failed,
  disabled,
  openSignal,
  contextUsage = null,
  conversationMetaLabel = null,
  hidePulseIdentity = false,
}: ChatHeaderCenterPillProps) {
  const { t } = useI18n()
  const isPulseConversation = conversationMode === 'friend' || conversationMode === 'pulse'
  const showPulseIdentity = isPulseConversation && !hidePulseIdentity
  const resolvedPulseName = pulseName?.trim() || t('pulse.aria.defaultName')
  const resolvedPulseIdentity = resolvePulseAvatarIdentity(
    pulseMascotFamily,
    pulseMascotPreset,
    pulseMascotConfig,
  )
  const resolvedPulseState = pulseAvatarState ?? 'idle'
  const showContextAlert = Boolean(contextUsage && contextUsage.percentage >= 75)
  const clampedPercent = contextUsage ? Math.min(100, Math.max(0, contextUsage.percentage)) : 0
  const dashOffset = ARC_CIRCUMFERENCE * (1 - clampedPercent / 100)
  const alertTone = contextUsage && contextUsage.percentage >= 90 ? 'danger' : 'warn'
  const isVisuallyEmpty = !showPulseIdentity && !provider && !showContextAlert

  return (
    <div
      className={`orin-glass-pill chat-header-center-pill${
        isPulseConversation ? ' chat-header-center-pill--pulse' : ''
      }${isVisuallyEmpty ? ' chat-header-center-pill--empty' : ''}`}
      data-testid="chat-header-center-pill"
    >
      {showPulseIdentity && (
        <span
          className="chat-header-center-pill__pulse"
          data-testid="chat-header-pulse-indicator"
        >
          <PulseAvatar
            family={resolvedPulseIdentity.family}
            preset={resolvedPulseIdentity.preset}
            config={pulseMascotConfig}
            state={resolvedPulseState}
            size={22}
            layoutId={pulseAvatarLayoutId}
            decorative
            testId="chat-header-pulse-avatar"
          />
          <span className="chat-header-center-pill__pulse-name">
            {t('header.modelPill.pulseWithName', { name: resolvedPulseName })}
          </span>
        </span>
      )}

      {showPulseIdentity && provider && (
        <span className="chat-header-center-pill__divider" aria-hidden="true" />
      )}

      {provider && (
        <ModelPicker
          variant="unified"
          compactAutoLabel
          providers={providers}
          provider={provider}
          onProviderChange={onProviderChange}
          models={models}
          modelId={modelId}
          onModelChange={onModelChange}
          onSelectAuto={onSelectAuto}
          sharedPoolReady={sharedPoolReady}
          loading={loading}
          failed={failed}
          disabled={disabled}
          openSignal={openSignal}
        />
      )}

      {showContextAlert && contextUsage && (
        <span
          className={`chat-header-center-pill__context-alert${alertTone === 'danger' ? ' is-danger' : ''}`}
          data-testid="header-context-alert"
          data-tone={alertTone}
          title={t('header.modelPill.contextUsage', { percent: contextUsage.percentage })}
          aria-label={t('header.modelPill.contextUsage', { percent: contextUsage.percentage })}
        >
          <svg
            className="chat-header-center-pill__arc"
            viewBox="0 0 14 14"
            fill="none"
            aria-hidden="true"
          >
            <circle
              className="chat-header-center-pill__arc-track"
              cx="7"
              cy="7"
              r={ARC_RADIUS}
              strokeWidth="1.8"
            />
            <circle
              className="chat-header-center-pill__arc-fill"
              cx="7"
              cy="7"
              r={ARC_RADIUS}
              strokeWidth="1.8"
              strokeDasharray={ARC_CIRCUMFERENCE}
              strokeDashoffset={dashOffset}
            />
          </svg>
          <span>{contextUsage.percentage}%</span>
        </span>
      )}

      {conversationMetaLabel && (
        <span className="chat__model visually-hidden">{conversationMetaLabel}</span>
      )}
    </div>
  )
}
