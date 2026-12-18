import { useId, type JSX } from 'react'
import {
  AVATAR_COLOR_PALETTES,
  SHAPE_SPECS,
  resolveOrbStyle,
} from './avatarGeometry'
import {
  clampAudioLevel,
  normalizeAvatarSize,
  toClassicSemanticState,
  type OrbPreset,
  type PulseAvatarAccessory,
  type PulseAvatarConfig,
  type PulseAvatarEyeStyle,
  type PulseAvatarEyewear,
  type PulseSemanticState,
} from './types'

export type OrbAvatarProps = {
  preset: OrbPreset
  config?: PulseAvatarConfig | null
  state: PulseSemanticState
  size?: number
  audioLevel?: number
  accentColor?: string
  reducedMotion?: boolean
}

function renderEyes({
  eyeStyle,
  state,
  leftX,
  rightX,
  eyeY,
  gazeX,
  gazeY,
  featureColor,
  isListening,
  isSpeaking,
}: {
  eyeStyle: PulseAvatarEyeStyle
  state: PulseSemanticState
  leftX: number
  rightX: number
  eyeY: number
  gazeX: number
  gazeY: number
  featureColor: string
  isListening: boolean
  isSpeaking: boolean
}): JSX.Element {
  if (state === 'paused') {
    return (
      <g className="pulse-orb__eyes" data-pulse-layer="paused-eyes">
        <path
          d={`M ${leftX - 5} ${eyeY} Q ${leftX} ${eyeY + 4.5} ${leftX + 5} ${eyeY}`}
          stroke={featureColor}
          strokeWidth="2.4"
          strokeLinecap="round"
        />
        <path
          d={`M ${rightX - 5} ${eyeY} Q ${rightX} ${eyeY + 4.5} ${rightX + 5} ${eyeY}`}
          stroke={featureColor}
          strokeWidth="2.4"
          strokeLinecap="round"
        />
      </g>
    )
  }

  if (state === 'celebrating') {
    return (
      <g className="pulse-orb__eyes" data-pulse-layer="eyes">
        <path
          d={`M ${leftX - 5.2} ${eyeY + 1.5} Q ${leftX} ${eyeY - 5.2} ${leftX + 5.2} ${eyeY + 1.5}`}
          stroke={featureColor}
          strokeWidth="2.6"
          strokeLinecap="round"
        />
        <path
          d={`M ${rightX - 5.2} ${eyeY + 1.5} Q ${rightX} ${eyeY - 5.2} ${rightX + 5.2} ${eyeY + 1.5}`}
          stroke={featureColor}
          strokeWidth="2.6"
          strokeLinecap="round"
        />
      </g>
    )
  }

  const lx = leftX + gazeX
  const rx = rightX + gazeX
  const cy = eyeY + gazeY

  if (eyeStyle === 'wide') {
    const outerR = isListening ? 7.6 : 7.0
    const pupilR = isListening ? 4.3 : 3.9
    return (
      <g className="pulse-orb__eyes pulse-avatar__eyes-blink" data-pulse-layer="eyes">
        <circle cx={leftX} cy={eyeY} r={outerR} fill="#FFFFFF" stroke={featureColor} strokeOpacity="0.14" strokeWidth="1" />
        <circle cx={rightX} cy={eyeY} r={outerR} fill="#FFFFFF" stroke={featureColor} strokeOpacity="0.14" strokeWidth="1" />
        <circle cx={lx} cy={cy} r={pupilR} fill={featureColor} />
        <circle cx={rx} cy={cy} r={pupilR} fill={featureColor} />
        <circle cx={lx - 1.3} cy={cy - 1.4} r="1.4" fill="#FFFFFF" opacity="0.92" />
        <circle cx={rx - 1.3} cy={cy - 1.4} r="1.4" fill="#FFFFFF" opacity="0.92" />
      </g>
    )
  }

  if (eyeStyle === 'happy') {
    return (
      <g className="pulse-orb__eyes" data-pulse-layer="eyes">
        <path
          d={`M ${lx - 5} ${cy + 1.5} Q ${lx} ${cy - 4.4} ${lx + 5} ${cy + 1.5}`}
          stroke={featureColor}
          strokeWidth="2.5"
          strokeLinecap="round"
        />
        <path
          d={`M ${rx - 5} ${cy + 1.5} Q ${rx} ${cy - 4.4} ${rx + 5} ${cy + 1.5}`}
          stroke={featureColor}
          strokeWidth="2.5"
          strokeLinecap="round"
        />
      </g>
    )
  }

  if (eyeStyle === 'calm') {
    return (
      <g className="pulse-orb__eyes" data-pulse-layer="eyes">
        <path
          d={`M ${lx - 4.6} ${cy - 0.5} Q ${lx} ${cy + 3.8} ${lx + 4.6} ${cy - 0.5}`}
          stroke={featureColor}
          strokeWidth="2.3"
          strokeLinecap="round"
        />
        <path
          d={`M ${rx - 4.6} ${cy - 0.5} Q ${rx} ${cy + 3.8} ${rx + 4.6} ${cy - 0.5}`}
          stroke={featureColor}
          strokeWidth="2.3"
          strokeLinecap="round"
        />
      </g>
    )
  }

  if (eyeStyle === 'sparkle') {
    const ry = isListening ? 6.4 : isSpeaking ? 5.8 : 6.0
    return (
      <g className="pulse-orb__eyes pulse-avatar__eyes-blink" data-pulse-layer="eyes">
        <ellipse cx={lx} cy={cy} rx="4.4" ry={ry} fill={featureColor} />
        <ellipse cx={rx} cy={cy} rx="4.4" ry={ry} fill={featureColor} />
        <circle cx={lx - 1.3} cy={cy - 2} r="1.65" fill="#FFFFFF" opacity="0.95" />
        <circle cx={rx - 1.3} cy={cy - 2} r="1.65" fill="#FFFFFF" opacity="0.95" />
        <circle cx={lx + 1.3} cy={cy + 1.7} r="0.9" fill="#FFFFFF" opacity="0.72" />
        <circle cx={rx + 1.3} cy={cy + 1.7} r="0.9" fill="#FFFFFF" opacity="0.72" />
      </g>
    )
  }

  // 'classic': Iconic cute slightly tilted ovals (Orin + Dots style)
  const eyeRy = isListening ? 6.6 : isSpeaking ? 6.0 : 5.8
  return (
    <g className="pulse-orb__eyes pulse-avatar__eyes-blink" data-pulse-layer="eyes">
      <ellipse
        cx={lx}
        cy={cy}
        rx="3.7"
        ry={eyeRy}
        fill={featureColor}
        transform={`rotate(-5 ${lx} ${cy})`}
      />
      <ellipse
        cx={rx}
        cy={cy}
        rx="3.7"
        ry={eyeRy}
        fill={featureColor}
        transform={`rotate(-5 ${rx} ${cy})`}
      />
      <circle cx={lx - 1.0} cy={cy - 2.0} r="1.15" fill="#FFFFFF" opacity="0.72" />
      <circle cx={rx - 1.0} cy={cy - 2.0} r="1.15" fill="#FFFFFF" opacity="0.72" />
    </g>
  )
}

function renderEyewear({
  eyewear,
  leftX,
  rightX,
  eyeY,
  featureColor,
}: {
  eyewear: PulseAvatarEyewear
  leftX: number
  rightX: number
  eyeY: number
  featureColor: string
}): JSX.Element | null {
  if (eyewear === 'none') return null
  const midX = (leftX + rightX) / 2

  if (eyewear === 'round') {
    const r = Math.min(10.5, Math.max(8.5, (rightX - leftX) * 0.4))
    return (
      <g className="pulse-orb__eyewear" data-pulse-layer="eyewear">
        <circle cx={leftX} cy={eyeY} r={r} fill="#FFFFFF" fillOpacity="0.16" stroke={featureColor} strokeWidth="2.0" />
        <circle cx={rightX} cy={eyeY} r={r} fill="#FFFFFF" fillOpacity="0.16" stroke={featureColor} strokeWidth="2.0" />
        <path
          d={`M ${leftX + r} ${eyeY - 0.5} Q ${midX} ${eyeY - 2.8} ${rightX - r} ${eyeY - 0.5}`}
          stroke={featureColor}
          strokeWidth="1.9"
          strokeLinecap="round"
        />
      </g>
    )
  }

  if (eyewear === 'shades') {
    const w = Math.max(17, (rightX - leftX) * 0.72)
    const h = 13
    return (
      <g className="pulse-orb__eyewear" data-pulse-layer="eyewear">
        <rect
          x={leftX - w / 2 - 1}
          y={eyeY - h / 2}
          width={w}
          height={h}
          rx="4.2"
          fill="#1D1E26"
          stroke="#111218"
          strokeWidth="1.2"
        />
        <rect
          x={rightX - w / 2 + 1}
          y={eyeY - h / 2}
          width={w}
          height={h}
          rx="4.2"
          fill="#1D1E26"
          stroke="#111218"
          strokeWidth="1.2"
        />
        <line
          x1={leftX + w / 2 - 1}
          y1={eyeY - 2.5}
          x2={rightX - w / 2 + 1}
          y2={eyeY - 2.5}
          stroke="#1D1E26"
          strokeWidth="2.6"
          strokeLinecap="round"
        />
        <path
          d={`M ${leftX - w / 2 + 2.5} ${eyeY - 3} L ${leftX - w / 2 + 6.5} ${eyeY - 3}`}
          stroke="#FFFFFF"
          strokeOpacity="0.32"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
        <path
          d={`M ${rightX - w / 2 + 4.5} ${eyeY - 3} L ${rightX - w / 2 + 8.5} ${eyeY - 3}`}
          stroke="#FFFFFF"
          strokeOpacity="0.32"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
      </g>
    )
  }

  if (eyewear === 'tinted') {
    const r = Math.min(10.5, Math.max(8.5, (rightX - leftX) * 0.4))
    return (
      <g className="pulse-orb__eyewear" data-pulse-layer="eyewear">
        <circle cx={leftX} cy={eyeY} r={r} fill="#231D2C" fillOpacity="0.86" stroke="#17131E" strokeWidth="1.6" />
        <circle cx={rightX} cy={eyeY} r={r} fill="#231D2C" fillOpacity="0.86" stroke="#17131E" strokeWidth="1.6" />
        <path
          d={`M ${leftX + r - 1} ${eyeY - 0.5} Q ${midX} ${eyeY - 2.6} ${rightX - r + 1} ${eyeY - 0.5}`}
          stroke="#17131E"
          strokeWidth="2.1"
          strokeLinecap="round"
        />
        <path
          d={`M ${leftX - 4.5} ${eyeY - 3.6} Q ${leftX - 1.5} ${eyeY - 5.2} ${leftX + 1.2} ${eyeY - 4.0}`}
          stroke="#FFFFFF"
          strokeOpacity="0.34"
          strokeWidth="1.4"
          strokeLinecap="round"
        />
        <path
          d={`M ${rightX - 4.5} ${eyeY - 3.6} Q ${rightX - 1.5} ${eyeY - 5.2} ${rightX + 1.2} ${eyeY - 4.0}`}
          stroke="#FFFFFF"
          strokeOpacity="0.34"
          strokeWidth="1.4"
          strokeLinecap="round"
        />
      </g>
    )
  }

  // 'monocle' on right eye with a gentle curved chain
  const r = 9.2
  return (
    <g className="pulse-orb__eyewear" data-pulse-layer="eyewear">
      <circle
        cx={rightX}
        cy={eyeY}
        r={r}
        fill="#FFFFFF"
        fillOpacity="0.18"
        stroke={featureColor}
        strokeWidth="2.1"
      />
      <path
        d={`M ${rightX + r - 1} ${eyeY + 3.5} Q ${rightX + r + 4.5} ${eyeY + 12} ${rightX + r + 1} ${eyeY + 21}`}
        stroke={featureColor}
        strokeWidth="1.6"
        strokeLinecap="round"
        fill="none"
      />
    </g>
  )
}

function renderAccessory({
  accessory,
  topAnchorY,
  bottomAnchorY,
  eyeY,
  earSpanX,
  hasTopEars,
}: {
  accessory: PulseAvatarAccessory
  topAnchorY: number
  bottomAnchorY: number
  eyeY: number
  earSpanX: number
  hasTopEars?: boolean
}): JSX.Element | null {
  if (accessory === 'none') return null

  if (accessory === 'bowtie') {
    const y = Math.min(99, bottomAnchorY - 2)
    return (
      <g className="pulse-orb__accessory" data-pulse-layer="accessory">
        <path
          d={`M 60 ${y} L 44 ${y - 7.5} C 41 ${y - 4}, 41 ${y + 4}, 44 ${y + 7.5} Z`}
          fill="#262730"
          stroke="#181920"
          strokeWidth="1"
          strokeLinejoin="round"
        />
        <path
          d={`M 60 ${y} L 76 ${y - 7.5} C 79 ${y - 4}, 79 ${y + 4}, 76 ${y + 7.5} Z`}
          fill="#262730"
          stroke="#181920"
          strokeWidth="1"
          strokeLinejoin="round"
        />
        <path
          d={`M 45.5 ${y - 4.5} L 54.5 ${y - 1.2}`}
          stroke="#FFFFFF"
          strokeOpacity="0.2"
          strokeWidth="1.2"
          strokeLinecap="round"
        />
        <path
          d={`M 74.5 ${y - 4.5} L 65.5 ${y - 1.2}`}
          stroke="#FFFFFF"
          strokeOpacity="0.2"
          strokeWidth="1.2"
          strokeLinecap="round"
        />
        <rect x="56.5" y={y - 3.6} width="7" height="7.2" rx="2.6" fill="#323440" />
      </g>
    )
  }

  if (accessory === 'headphones') {
    const cupY = eyeY + 2
    const leftCupX = 60 - earSpanX - 1
    const rightCupX = 60 + earSpanX + 1
    const bandTopY = Math.max(14, topAnchorY - (hasTopEars ? 2 : 7))
    return (
      <g className="pulse-orb__accessory" data-pulse-layer="accessory">
        <path
          d={`M ${leftCupX + 2} ${cupY - 2} C ${leftCupX + 2} ${bandTopY}, ${rightCupX - 2} ${bandTopY}, ${rightCupX - 2} ${cupY - 2}`}
          stroke="#262730"
          strokeWidth="4.2"
          strokeLinecap="round"
          fill="none"
        />
        <rect x={leftCupX - 4.5} y={cupY - 8.5} width="8.5" height="17" rx="4.2" fill="#23242C" />
        <rect x={rightCupX - 4} y={cupY - 8.5} width="8.5" height="17" rx="4.2" fill="#23242C" />
        <rect x={leftCupX - 2.2} y={cupY - 4.5} width="2.4" height="9" rx="1.2" fill="#FFFFFF" opacity="0.22" />
        <rect x={rightCupX - 0.2} y={cupY - 4.5} width="2.4" height="9" rx="1.2" fill="#FFFFFF" opacity="0.22" />
      </g>
    )
  }

  if (accessory === 'beret') {
    const y = topAnchorY + 2
    return (
      <g className="pulse-orb__accessory" data-pulse-layer="accessory">
        <path
          d={`M 35 ${y + 9} C 31 ${y - 4}, 47 ${y - 12}, 64 ${y - 10} C 79 ${y - 8}, 88 ${y + 1}, 84 ${y + 10} C 74 ${y + 5}, 48 ${y + 6}, 35 ${y + 9} Z`}
          fill="#262834"
          stroke="#191B24"
          strokeWidth="1.1"
        />
        <path
          d={`M 58 ${y - 10} C 59 ${y - 15}, 62 ${y - 16}, 64 ${y - 14}`}
          stroke="#262834"
          strokeWidth="2.8"
          strokeLinecap="round"
        />
        <path
          d={`M 44 ${y - 2} Q 58 ${y - 6.5} 72 ${y - 2.5}`}
          stroke="#FFFFFF"
          strokeOpacity="0.18"
          strokeWidth="2"
          strokeLinecap="round"
        />
      </g>
    )
  }

  if (accessory === 'sprout') {
    const y = topAnchorY + 1
    return (
      <g className="pulse-orb__accessory" data-pulse-layer="accessory">
        <path
          d={`M 60 ${y + 3} Q 60 ${y - 6} 61 ${y - 11}`}
          stroke="#4F8E47"
          strokeWidth="2.6"
          strokeLinecap="round"
        />
        <path
          d={`M 60 ${y - 9} C 53 ${y - 17}, 44 ${y - 14}, 46 ${y - 7} C 48 ${y - 2}, 56 ${y - 4}, 60 ${y - 9} Z`}
          fill="#7ED174"
          stroke="#4F8E47"
          strokeWidth="1"
        />
        <path
          d={`M 61 ${y - 10} C 67 ${y - 18}, 76 ${y - 15}, 74 ${y - 8} C 72 ${y - 3}, 65 ${y - 5}, 61 ${y - 10} Z`}
          fill="#99DF8C"
          stroke="#4F8E47"
          strokeWidth="1"
        />
      </g>
    )
  }

  // 'halo': floating cute pompom / antenna dot on top (inspired by yellow diamond in Dots ref)
  const y = Math.max(12, topAnchorY - 8)
  return (
    <g className="pulse-orb__accessory" data-pulse-layer="accessory">
      <circle cx="60" cy={y} r="7.5" fill="#F5DF7B" stroke="#FFFFFF" strokeOpacity="0.7" strokeWidth="1.2" />
      <circle cx="57.5" cy={y - 2.3} r="2.2" fill="#FFFFFF" opacity="0.65" />
    </g>
  )
}

export function OrbAvatar({
  preset,
  config,
  state: rawState,
  size = 40,
  audioLevel = 0,
  accentColor,
}: OrbAvatarProps): JSX.Element {
  const state = toClassicSemanticState(rawState)
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const pxSize = normalizeAvatarSize(size)
  const level = clampAudioLevel(audioLevel)

  const resolved = resolveOrbStyle(preset, config)
  const palette = AVATAR_COLOR_PALETTES[resolved.color] ?? AVATAR_COLOR_PALETTES.pearl
  const shape = SHAPE_SPECS[resolved.shape] ?? SHAPE_SPECS.cloud

  const haloColor = accentColor ?? palette.halo
  const ringAccent = accentColor ?? palette.ringSoft

  const clipId = `pulse-orb-clip-${uid}`
  const haloGradId = `pulse-orb-halo-${uid}`
  const bodyGradId = `pulse-orb-body-${uid}`
  const innerShadeGradId = `pulse-orb-shade-${uid}`
  const rimGradId = `pulse-orb-rim-${uid}`
  const specGradId = `pulse-orb-spec-${uid}`
  const approvalGradId = `pulse-orb-approval-${uid}`

  const isListening = state === 'listening'
  const isSpeaking = state === 'speaking'
  const isVoiceActive = isListening || isSpeaking
  const isPaused = state === 'paused'

  const haloRadius = isVoiceActive ? 50 + level * 8 : 49
  const haloOpacity = isPaused ? 0.14 : isVoiceActive ? 0.34 + level * 0.28 : 0.24

  const gazeShiftX =
    state === 'observing' ? 2.4 : state === 'reflecting' ? -1.8 : state === 'orchestrating' ? 1.6 : 0
  const gazeShiftY =
    state === 'observing' ? -1.4 : state === 'reflecting' ? -2.2 : isListening ? -0.8 : 0

  const leftEyeX = 60 - shape.eyeSpread
  const rightEyeX = 60 + shape.eyeSpread
  const eyeY = shape.eyeY
  const mouthY = shape.mouthY
  const cheekY = shape.cheekY
  const cheekOffset = shape.eyeSpread + 7.5
  const mouthOpenRy = isSpeaking ? Math.max(2.6, 2.2 + level * 4.2) : 0

  const showMouth =
    isSpeaking ||
    state === 'celebrating' ||
    state === 'needs_approval' ||
    state === 'listening' ||
    resolved.shape === 'orin' ||
    resolved.shape === 'round'

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width={pxSize}
      height={pxSize}
      viewBox="0 0 120 120"
      fill="none"
      aria-hidden="true"
      focusable="false"
      className={`pulse-orb pulse-orb--${preset} pulse-orb--shape-${resolved.shape} pulse-orb--state-${state}`}
      data-pulse-renderer="orb"
      data-pulse-orb-preset={preset}
      data-pulse-shape={resolved.shape}
      data-pulse-color={resolved.color}
    >
      <defs>
        <clipPath id={clipId}>
          <path d={shape.path} />
        </clipPath>

        <radialGradient id={haloGradId} cx="50%" cy="50%" r="50%">
          <stop offset="32%" stopColor={haloColor} stopOpacity="0.42" />
          <stop offset="72%" stopColor={haloColor} stopOpacity="0.12" />
          <stop offset="100%" stopColor={haloColor} stopOpacity="0" />
        </radialGradient>

        {/* Plush 3D matte/frosted clay body fill */}
        <radialGradient id={bodyGradId} cx="32%" cy="24%" r="78%" fx="30%" fy="22%">
          <stop offset="0%" stopColor={palette.top} />
          <stop offset="56%" stopColor={palette.mid} />
          <stop offset="100%" stopColor={palette.deep} />
        </radialGradient>

        {/* Gentle ambient bounce at bottom right for soft plush depth */}
        <radialGradient id={innerShadeGradId} cx="72%" cy="84%" r="60%">
          <stop offset="0%" stopColor={palette.deep} stopOpacity="0.45" />
          <stop offset="65%" stopColor={palette.deep} stopOpacity="0.08" />
          <stop offset="100%" stopColor={palette.deep} stopOpacity="0" />
        </radialGradient>

        <linearGradient id={rimGradId} x1="16%" y1="12%" x2="86%" y2="90%">
          <stop offset="0%" stopColor={palette.rim} stopOpacity="0.86" />
          <stop offset="52%" stopColor={palette.rim} stopOpacity="0.22" />
          <stop offset="100%" stopColor={palette.deep} stopOpacity="0.32" />
        </linearGradient>

        <radialGradient id={specGradId} cx="42%" cy="38%" r="58%">
          <stop offset="0%" stopColor="#FFFFFF" stopOpacity="0.62" />
          <stop offset="62%" stopColor="#FFFFFF" stopOpacity="0.14" />
          <stop offset="100%" stopColor="#FFFFFF" stopOpacity="0" />
        </radialGradient>

        <linearGradient id={approvalGradId} x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stopColor="#E9C675" stopOpacity="0.92" />
          <stop offset="55%" stopColor="#B4A4EF" stopOpacity="0.86" />
          <stop offset="100%" stopColor="#DFAF5C" stopOpacity="0.92" />
        </linearGradient>
      </defs>

      {/* Soft atmospheric halo */}
      <circle
        cx="60"
        cy="61"
        r={haloRadius}
        fill={`url(#${haloGradId})`}
        opacity={haloOpacity}
        className="pulse-orb__halo"
        data-pulse-layer="halo"
      />

      {/* State-specific subtle outer rings */}
      {state === 'observing' && (
        <g className="pulse-orb__scan" data-pulse-layer="scan-arc">
          <circle
            cx="60"
            cy="60"
            r="46.5"
            stroke={ringAccent}
            strokeWidth="1.5"
            strokeDasharray="24 268"
            strokeLinecap="round"
            opacity="0.78"
          />
        </g>
      )}

      {state === 'reflecting' && (
        <g className="pulse-orb__reflect-rings" data-pulse-layer="reflecting-rings">
          <circle
            cx="60"
            cy="60"
            r="46"
            stroke={ringAccent}
            strokeWidth="1.2"
            strokeDasharray="16 14"
            opacity="0.64"
          />
          <circle
            cx="60"
            cy="60"
            r="51.5"
            stroke={palette.top}
            strokeWidth="1"
            strokeDasharray="9 17"
            opacity="0.4"
          />
        </g>
      )}

      {isListening && (
        <g className="pulse-orb__voice-waves" data-pulse-layer="listening-waves">
          <circle
            cx="60"
            cy="60"
            r={46 + level * 5}
            stroke={ringAccent}
            strokeWidth="1.5"
            opacity={0.3 + level * 0.44}
          />
          <circle
            cx="60"
            cy="60"
            r={51 + level * 6}
            stroke={haloColor}
            strokeWidth="1.1"
            opacity={0.2 + level * 0.34}
          />
        </g>
      )}

      {isSpeaking && (
        <g className="pulse-orb__voice-waves pulse-orb__voice-waves--speaking" data-pulse-layer="speaking-waves">
          <circle
            cx="60"
            cy="60"
            r={45.5 + level * 5.5}
            stroke={ringAccent}
            strokeWidth="1.7"
            opacity={0.38 + level * 0.42}
          />
          <circle
            cx="60"
            cy="60"
            r={51 + level * 7}
            stroke={palette.top}
            strokeWidth="1.1"
            strokeDasharray="20 12"
            opacity={0.26 + level * 0.38}
          />
        </g>
      )}

      {state === 'needs_approval' && (
        <g className="pulse-orb__approval" data-pulse-layer="approval-pulse">
          <circle
            cx="60"
            cy="60"
            r="47.5"
            stroke={`url(#${approvalGradId})`}
            strokeWidth="2.1"
            opacity="0.9"
          />
          <circle
            cx="60"
            cy="60"
            r="52.5"
            stroke="#E9C675"
            strokeWidth="1"
            opacity="0.34"
          />
        </g>
      )}

      {/* Subtle grounded shadow */}
      <ellipse
        cx="60"
        cy="104"
        rx="24"
        ry="3.6"
        fill="var(--orin-mascot-shadow, rgba(0, 0, 0, 0.24))"
        opacity={isPaused ? 0.24 : 0.44}
        data-pulse-layer="shadow"
      />

      {/* Main plush silhouette + face + accessories */}
      <g className="pulse-orb__sphere" opacity={isPaused ? 0.62 : 1}>
        <path
          d={shape.path}
          fill={`url(#${bodyGradId})`}
          data-pulse-layer="body"
        />

        <g clipPath={`url(#${clipId})`}>
          {/* Soft internal plush shadow */}
          <rect x="14" y="14" width="92" height="92" fill={`url(#${innerShadeGradId})`} />

          {/* Soft pillowy specular highlight */}
          <ellipse
            cx={shape.specCx}
            cy={shape.specCy}
            rx="18"
            ry="11"
            transform={`rotate(-26 ${shape.specCx} ${shape.specCy})`}
            fill={`url(#${specGradId})`}
            data-pulse-layer="specular-highlight"
          />

          {/* Subtle rosy cheeks */}
          <g className="pulse-orb__cheeks" data-pulse-layer="cheeks" opacity={isPaused ? 0.14 : 0.32}>
            <ellipse cx={60 - cheekOffset} cy={cheekY} rx="5.2" ry="3.0" fill={palette.cheek} />
            <ellipse cx={60 + cheekOffset} cy={cheekY} rx="5.2" ry="3.0" fill={palette.cheek} />
          </g>
        </g>

        {/* Soft rim outline */}
        <path
          d={shape.path}
          fill="none"
          stroke={`url(#${rimGradId})`}
          strokeWidth="1.25"
          data-pulse-layer="glass-rim"
        />

        {/* Eyes */}
        {renderEyes({
          eyeStyle: resolved.eyes,
          state,
          leftX: leftEyeX,
          rightX: rightEyeX,
          eyeY,
          gazeX: gazeShiftX,
          gazeY: gazeShiftY,
          featureColor: palette.feature,
          isListening,
          isSpeaking,
        })}

        {/* Eyewear */}
        {renderEyewear({
          eyewear: resolved.eyewear,
          leftX: leftEyeX,
          rightX: rightEyeX,
          eyeY,
          featureColor: palette.feature,
        })}

        {/* Mouth (always present in DOM for semantic expression, subtle when calm) */}
        <g className="pulse-orb__mouth" data-pulse-layer="mouth">
          {isSpeaking ? (
            <ellipse
              cx="60"
              cy={mouthY + 0.5}
              rx="3.8"
              ry={mouthOpenRy}
              fill={palette.feature}
              opacity="0.88"
            />
          ) : state === 'needs_approval' ? (
            <circle
              cx="60"
              cy={mouthY + 0.5}
              r="2.4"
              stroke={palette.feature}
              strokeWidth="1.9"
              fill="none"
            />
          ) : state === 'celebrating' ? (
            <path
              d={`M 54.5 ${mouthY - 1} Q 60 ${mouthY + 6} 65.5 ${mouthY - 1}`}
              stroke={palette.feature}
              strokeWidth="2.2"
              strokeLinecap="round"
            />
          ) : isPaused ? (
            <path
              d={`M 57.5 ${mouthY} Q 60 ${mouthY + 1.5} 62.5 ${mouthY}`}
              stroke={palette.feature}
              strokeWidth="1.7"
              strokeLinecap="round"
              opacity="0.65"
            />
          ) : showMouth ? (
            <path
              d={`M 56.5 ${mouthY - 0.5} Q 60 ${mouthY + 3.4} 63.5 ${mouthY - 0.5}`}
              stroke={palette.feature}
              strokeWidth="2.0"
              strokeLinecap="round"
            />
          ) : (
            <path
              d={`M 57.5 ${mouthY - 0.3} Q 60 ${mouthY + 1.8} 62.5 ${mouthY - 0.3}`}
              stroke={palette.feature}
              strokeWidth="1.6"
              strokeLinecap="round"
              opacity="0.45"
            />
          )}
        </g>

        {/* Accessories (bowtie, headphones, beret, sprout, halo) */}
        {renderAccessory({
          accessory: resolved.accessory,
          topAnchorY: shape.topAnchorY,
          bottomAnchorY: shape.bottomAnchorY,
          eyeY,
          earSpanX: shape.earSpanX,
          hasTopEars: shape.hasTopEars,
        })}
      </g>

      {/* Orchestrating orbital satellites */}
      {state === 'orchestrating' && (
        <g className="pulse-orb__satellites" data-pulse-layer="orbit-satellites">
          <circle cx="60" cy="11" r="3.1" fill={palette.top} stroke={ringAccent} strokeWidth="0.9" />
          <circle cx="106" cy="76" r="2.5" fill={ringAccent} opacity="0.88" />
          <circle cx="14" cy="76" r="2.2" fill={palette.mid} opacity="0.84" />
        </g>
      )}

      {/* Celebrating soft sparkle particles */}
      {state === 'celebrating' && (
        <g className="pulse-orb__sparks" data-pulse-layer="celebration-sparks">
          <circle cx="24" cy="24" r="2.3" fill={palette.top} />
          <circle cx="96" cy="22" r="2.5" fill="#F2D07D" />
          <circle cx="104" cy="60" r="2.1" fill={ringAccent} />
          <circle cx="16" cy="66" r="2.1" fill={palette.mid} />
          <circle cx="88" cy="100" r="2.3" fill={palette.top} />
          <circle cx="32" cy="99" r="2" fill="#F2D07D" />
        </g>
      )}
    </svg>
  )
}
