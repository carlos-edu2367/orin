import { type CSSProperties, type JSX } from 'react'
import { motion, useReducedMotion } from 'motion/react'
import { useTheme } from '../../app/ThemeContext'
import { useI18n } from '../../i18n'
import { MascotAvatar } from './MascotAvatar'
import { OrbAvatar } from './OrbAvatar'
import { ClayAvatar } from './ClayAvatar'
import {
  clampAudioLevel,
  normalizeAvatarSize,
  normalizePulseSemanticState,
  parsePulseAvatarConfig,
  resolvePulseAvatarIdentity,
  type PulseAvatarProps,
} from './types'
import './pulseAvatar.css'

export function PulseAvatar({
  family,
  preset,
  config,
  state = 'idle',
  size = 40,
  audioLevel = 0,
  accentColor,
  layoutId,
  interactive = false,
  className,
  ariaLabel,
  reducedMotion,
  decorative = false,
  name,
  testId = 'pulse-avatar',
}: PulseAvatarProps): JSX.Element {
  const theme = useTheme()
  const osReducedMotion = useReducedMotion()
  const { t } = useI18n()

  const identity = resolvePulseAvatarIdentity(family, preset, config)
  const parsedConfig = parsePulseAvatarConfig(config)
  const resolvedState = normalizePulseSemanticState(state)
  const pxSize = normalizeAvatarSize(size)
  const clampedAudio = clampAudioLevel(audioLevel)
  const effectiveReducedMotion = Boolean(
    reducedMotion || theme.reduceMotion || osReducedMotion,
  )
  const isPausedLike = resolvedState === 'paused' || resolvedState === 'sleeping'
  const isAnimated =
    !effectiveReducedMotion && (identity.family === 'plush' ? pxSize > 28 : !isPausedLike)
  const isVoiceActive = resolvedState === 'listening' || resolvedState === 'speaking'

  const stateLabel = t(`pulse.states.${resolvedState}`)
  const resolvedName = name?.trim() || t('pulse.aria.defaultName')
  const computedAriaLabel =
    ariaLabel ?? t('pulse.aria.avatarLabel', { name: resolvedName, state: stateLabel })

  const rootStyle: CSSProperties = {
    width: `${pxSize}px`,
    height: `${pxSize}px`,
    ['--pulse-size' as string]: `${pxSize}px`,
    ['--pulse-audio-level' as string]: String(clampedAudio),
    ...(accentColor ? { ['--pulse-accent' as string]: accentColor } : {}),
  }

  const classes = [
    'pulse-avatar',
    `pulse-avatar--${identity.family}`,
    `pulse-avatar--preset-${identity.preset}`,
    `pulse-avatar--state-${resolvedState}`,
    isAnimated ? 'pulse-avatar--animated' : 'pulse-avatar--static',
    interactive ? 'pulse-avatar--interactive' : '',
    className ?? '',
  ]
    .filter(Boolean)
    .join(' ')

  // The 3D characters animate speech themselves (mouth, nod), so only SVG avatars pulse.
  const voiceScale =
    isVoiceActive && !effectiveReducedMotion && pxSize > 28 && identity.family !== 'plush'
      ? 1 + clampedAudio * 0.14
      : 1

  return (
    <motion.div
      {...(layoutId ? { layoutId } : {})}
      className={classes}
      style={rootStyle}
      data-testid={testId}
      data-pulse-family={identity.family}
      data-pulse-preset={identity.preset}
      data-pulse-state={resolvedState}
      data-pulse-audio-level={clampedAudio.toFixed(2)}
      data-pulse-reduced-motion={effectiveReducedMotion ? 'true' : 'false'}
      role={decorative ? undefined : 'img'}
      aria-label={decorative ? undefined : computedAriaLabel}
      aria-hidden={decorative ? 'true' : undefined}
      animate={{ scale: voiceScale }}
      whileHover={interactive && !effectiveReducedMotion ? { scale: 1.06 } : undefined}
      whileTap={interactive && !effectiveReducedMotion ? { scale: 0.96 } : undefined}
      transition={
        effectiveReducedMotion
          ? { duration: 0.01 }
          : { type: 'spring', stiffness: 360, damping: 28, mass: 0.7 }
      }
    >
      {identity.family === 'plush' ? (
        <ClayAvatar
          preset={identity.preset}
          state={resolvedState}
          size={pxSize}
          audioLevel={clampedAudio}
          reducedMotion={effectiveReducedMotion}
        />
      ) : identity.family === 'orb' ? (
        <OrbAvatar
          preset={identity.preset}
          config={parsedConfig}
          state={resolvedState}
          size={pxSize}
          audioLevel={clampedAudio}
          accentColor={accentColor}
          reducedMotion={effectiveReducedMotion}
        />
      ) : (
        <MascotAvatar
          preset={identity.preset}
          config={parsedConfig}
          state={resolvedState}
          size={pxSize}
          audioLevel={clampedAudio}
          accentColor={accentColor}
          reducedMotion={effectiveReducedMotion}
        />
      )}
    </motion.div>
  )
}
