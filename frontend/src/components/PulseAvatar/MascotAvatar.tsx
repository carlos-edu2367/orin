import { useId, type JSX } from 'react'
import { AVATAR_COLOR_PALETTES } from './avatarGeometry'
import {
  clampAudioLevel,
  normalizeAvatarSize,
  toClassicSemanticState,
  type MascotPreset,
  type PulseAvatarConfig,
  type PulseSemanticState,
} from './types'

export type MascotAvatarProps = {
  preset: MascotPreset
  config?: PulseAvatarConfig | null
  state: PulseSemanticState
  size?: number
  audioLevel?: number
  accentColor?: string
  reducedMotion?: boolean
}

type MascotPalette = {
  bodyTop: string
  bodyMid: string
  bodyDeep: string
  rimStart: string
  rimEnd: string
  halo: string
  feature: string
  cheek: string
  accent: string
}

const MASCOT_PALETTES: Readonly<Record<MascotPreset, MascotPalette>> = {
  orin_glass: {
    bodyTop: '#EFEAFA',
    bodyMid: '#C8B9F2',
    bodyDeep: '#9784D4',
    rimStart: '#FFFFFF',
    rimEnd: '#DFD4FA',
    halo: '#B4A4EF',
    feature: '#262134',
    cheek: '#EC9AB5',
    accent: '#C7B8F5',
  },
  orin_soft_3d: {
    bodyTop: '#ECE6FC',
    bodyMid: '#B9A7EE',
    bodyDeep: '#8A74CE',
    rimStart: '#F7F4FF',
    rimEnd: '#D6CBF9',
    halo: '#B4A4EF',
    feature: '#272235',
    cheek: '#EC9EB8',
    accent: '#D5C8FB',
  },
  spark_spirit: {
    // Cozy chubby water-drop / flame spirit inspired by Dots custom mascots
    bodyTop: '#D4F0FC',
    bodyMid: '#86C9F2',
    bodyDeep: '#569ED6',
    rimStart: '#FFFFFF',
    rimEnd: '#C1E6FB',
    halo: '#88C8F0',
    feature: '#1E2C3E',
    cheek: '#F39CB2',
    accent: '#B5E2FA',
  },
  pixel_companion: {
    // Retro-cute pastel pixel bot with antenna & glowing screen face
    bodyTop: '#E5ECF8',
    bodyMid: '#C4D0E6',
    bodyDeep: '#97A7C6',
    rimStart: '#FFFFFF',
    rimEnd: '#D9E2F2',
    halo: '#99B7EA',
    feature: '#1D2940',
    cheek: '#F19DB3',
    accent: '#7EA9F4',
  },
}

const CANONICAL_ORIN_BODY =
  'M 55 46 ' +
  'C 48 29, 58 21, 68 35 ' +
  'C 74 14, 95 18, 87 37 ' +
  'C 115 38, 137 66, 139 96 ' +
  'C 142 125, 121 138, 81 139 ' +
  'C 42 140, 20 128, 21 102 ' +
  'C 22 77, 35 55, 55 46 Z'

const DROP_SPIRIT_BODY =
  'M 80 20 ' +
  'C 95 40, 124 66, 124 96 ' +
  'C 124 123, 105 138, 80 138 ' +
  'C 55 138, 36 123, 36 96 ' +
  'C 36 66, 65 40, 80 20 Z'

function resolveMascotPalette(preset: MascotPreset, config?: PulseAvatarConfig | null): MascotPalette {
  const base = MASCOT_PALETTES[preset] ?? MASCOT_PALETTES.orin_glass
  if (!config?.color) return base
  const override = AVATAR_COLOR_PALETTES[config.color]
  if (!override) return base
  return {
    bodyTop: override.top,
    bodyMid: override.mid,
    bodyDeep: override.deep,
    rimStart: override.rim,
    rimEnd: override.ringSoft,
    halo: override.halo,
    feature: override.feature,
    cheek: override.cheek,
    accent: override.mid,
  }
}

export function MascotAvatar({
  preset,
  config,
  state: rawState,
  size = 40,
  audioLevel = 0,
  accentColor,
}: MascotAvatarProps): JSX.Element {
  const state = toClassicSemanticState(rawState)
  const uid = useId().replace(/[^a-zA-Z0-9_-]/g, '')
  const pxSize = normalizeAvatarSize(size)
  const level = clampAudioLevel(audioLevel)
  const palette = resolveMascotPalette(preset, config)
  const haloColor = accentColor ?? palette.halo
  const bodyMidColor = accentColor && preset === 'orin_glass' && !config?.color ? accentColor : palette.bodyMid

  const haloGradId = `pulse-mascot-halo-${uid}`
  const bodyGradId = `pulse-mascot-body-${uid}`
  const rimGradId = `pulse-mascot-rim-${uid}`
  const specGradId = `pulse-mascot-spec-${uid}`
  const approvalGradId = `pulse-mascot-approval-${uid}`
  const screenGradId = `pulse-mascot-screen-${uid}`

  const isListening = state === 'listening'
  const isSpeaking = state === 'speaking'
  const isVoiceActive = isListening || isSpeaking
  const isPaused = state === 'paused'
  const isGlass = preset === 'orin_glass'
  const isPixel = preset === 'pixel_companion'
  const isDrop = preset === 'spark_spirit'

  const gazeShiftX =
    state === 'observing' ? 4 : state === 'reflecting' ? -3 : state === 'orchestrating' ? 2.5 : 0
  const gazeShiftY =
    state === 'observing' ? -2.2 : state === 'reflecting' ? -3.2 : isListening ? -1.4 : 0

  const leftEyeX = isPixel ? 64 : isDrop ? 65 : 61
  const rightEyeX = isPixel ? 96 : isDrop ? 95 : 101
  const eyeY = isPixel ? 86 : isDrop ? 96 : 87
  const mouthY = isPixel ? 102 : isDrop ? 110 : 105
  const eyeRy = isListening ? 11.2 : isSpeaking ? 9.8 : 9.6
  const mouthOpenRy = isSpeaking ? Math.max(3.6, 3.2 + level * 6.5) : 0
  const featureColor = isPixel ? '#FFFFFF' : palette.feature

  const eyewear = config?.eyewear ?? 'none'
  const accessory = config?.accessory ?? 'none'

  return (
    <svg
      xmlns="http://www.w3.org/2000/svg"
      width={pxSize}
      height={pxSize}
      viewBox="0 0 160 160"
      fill="none"
      aria-hidden="true"
      focusable="false"
      className={`pulse-mascot pulse-mascot--${preset} pulse-mascot--state-${state}`}
      data-pulse-renderer="mascot"
      data-pulse-mascot-preset={preset}
    >
      <defs>
        <radialGradient id={haloGradId} cx="50%" cy="50%" r="50%">
          <stop offset="32%" stopColor={haloColor} stopOpacity="0.38" />
          <stop offset="72%" stopColor={haloColor} stopOpacity="0.1" />
          <stop offset="100%" stopColor={haloColor} stopOpacity="0" />
        </radialGradient>

        <radialGradient id={bodyGradId} cx="34%" cy="28%" r="74%" fx="32%" fy="26%">
          <stop offset="0%" stopColor={palette.bodyTop} stopOpacity={isGlass ? 0.94 : 1} />
          <stop offset="56%" stopColor={bodyMidColor} stopOpacity={isGlass ? 0.8 : 1} />
          <stop offset="100%" stopColor={palette.bodyDeep} stopOpacity={isGlass ? 0.9 : 1} />
        </radialGradient>

        <linearGradient id={rimGradId} x1="15%" y1="10%" x2="88%" y2="92%">
          <stop offset="0%" stopColor={palette.rimStart} stopOpacity="0.9" />
          <stop offset="50%" stopColor={accentColor ?? palette.rimEnd} stopOpacity="0.4" />
          <stop offset="100%" stopColor={palette.rimStart} stopOpacity="0.16" />
        </linearGradient>

        <radialGradient id={specGradId} cx="42%" cy="38%" r="58%">
          <stop offset="0%" stopColor="#FFFFFF" stopOpacity="0.72" />
          <stop offset="68%" stopColor="#FFFFFF" stopOpacity="0.16" />
          <stop offset="100%" stopColor="#FFFFFF" stopOpacity="0" />
        </radialGradient>

        <linearGradient id={screenGradId} x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stopColor="#5D92F2" />
          <stop offset="100%" stopColor="#3B6CD0" />
        </linearGradient>

        <linearGradient id={approvalGradId} x1="0%" y1="0%" x2="100%" y2="100%">
          <stop offset="0%" stopColor="#E9C675" stopOpacity="0.92" />
          <stop offset="52%" stopColor="#B4A4EF" stopOpacity="0.86" />
          <stop offset="100%" stopColor="#DFAF5C" stopOpacity="0.92" />
        </linearGradient>
      </defs>

      {/* Atmospheric halo */}
      <circle
        cx="80"
        cy="82"
        r={isVoiceActive ? 64 + level * 10 : 62}
        fill={`url(#${haloGradId})`}
        opacity={isPaused ? 0.14 : isVoiceActive ? 0.36 + level * 0.28 : 0.24}
        className="pulse-mascot__halo"
        data-pulse-layer="halo"
      />

      {/* State outer cues */}
      {state === 'observing' && (
        <g className="pulse-mascot__scan" data-pulse-layer="observing-gaze">
          <circle
            cx="80"
            cy="82"
            r="64"
            stroke={palette.rimEnd}
            strokeWidth="1.7"
            strokeDasharray="28 340"
            strokeLinecap="round"
            opacity="0.82"
          />
        </g>
      )}

      {state === 'reflecting' && (
        <g className="pulse-mascot__reflect" data-pulse-layer="reflecting-rings">
          <ellipse
            cx="80"
            cy="82"
            rx="66"
            ry="58"
            stroke={palette.rimEnd}
            strokeWidth="1.4"
            strokeDasharray="16 14"
            opacity="0.68"
          />
        </g>
      )}

      {isListening && (
        <g className="pulse-mascot__voice-waves" data-pulse-layer="listening-waves">
          <circle
            cx="80"
            cy="82"
            r={62 + level * 7}
            stroke={palette.rimEnd}
            strokeWidth="1.7"
            opacity={0.32 + level * 0.44}
          />
          <circle
            cx="80"
            cy="82"
            r={69 + level * 9}
            stroke={haloColor}
            strokeWidth="1.2"
            opacity={0.2 + level * 0.36}
          />
        </g>
      )}

      {isSpeaking && (
        <g className="pulse-mascot__voice-waves" data-pulse-layer="speaking-waves">
          <circle
            cx="80"
            cy="82"
            r={63 + level * 8}
            stroke={palette.accent}
            strokeWidth="1.9"
            opacity={0.38 + level * 0.42}
          />
          <circle
            cx="80"
            cy="82"
            r={70 + level * 9}
            stroke={palette.rimEnd}
            strokeWidth="1.2"
            strokeDasharray="20 12"
            opacity={0.24 + level * 0.36}
          />
        </g>
      )}

      {state === 'needs_approval' && (
        <g className="pulse-mascot__approval" data-pulse-layer="approval-pulse">
          <circle
            cx="80"
            cy="82"
            r="65"
            stroke={`url(#${approvalGradId})`}
            strokeWidth="2.4"
            opacity="0.9"
          />
        </g>
      )}

      {/* Ground shadow */}
      <ellipse
        cx="80"
        cy="147"
        rx={isPixel ? 34 : isDrop ? 32 : 42}
        ry="5.5"
        fill="var(--orin-mascot-shadow, rgba(0, 0, 0, 0.24))"
        opacity={isPaused ? 0.28 : 0.48}
        data-pulse-layer="shadow"
      />

      {/* Mascot body silhouette */}
      <g className="pulse-mascot__body-group" opacity={isPaused ? 0.6 : 1}>
        {(preset === 'orin_glass' || preset === 'orin_soft_3d') && (
          <>
            <path
              d={CANONICAL_ORIN_BODY}
              fill={`url(#${bodyGradId})`}
              stroke={`url(#${rimGradId})`}
              strokeWidth={preset === 'orin_glass' ? '1.8' : '1.1'}
              data-pulse-layer="body"
            />
            <ellipse
              cx="58"
              cy="62"
              rx="22"
              ry="11"
              transform="rotate(-28 58 62)"
              fill={`url(#${specGradId})`}
              opacity={preset === 'orin_glass' ? 0.95 : 0.6}
              data-pulse-layer="specular-highlight"
            />
            <ellipse cx="47" cy="100" rx="7.5" ry="4.2" fill={palette.cheek} opacity="0.34" />
            <ellipse cx="114" cy="99" rx="7.5" ry="4.2" fill={palette.cheek} opacity="0.34" />
          </>
        )}

        {isDrop && (
          <>
            <path
              d={DROP_SPIRIT_BODY}
              fill={`url(#${bodyGradId})`}
              stroke={`url(#${rimGradId})`}
              strokeWidth="1.6"
              data-pulse-layer="body"
            />
            {/* Cute little arms on sides */}
            <ellipse cx="34" cy="104" rx="8" ry="5.5" transform="rotate(-22 34 104)" fill={palette.bodyMid} />
            <ellipse cx="126" cy="104" rx="8" ry="5.5" transform="rotate(22 126 104)" fill={palette.bodyMid} />
            {/* Water-drop highlight */}
            <ellipse
              cx="66"
              cy="64"
              rx="12"
              ry="18"
              transform="rotate(22 66 64)"
              fill={`url(#${specGradId})`}
              data-pulse-layer="specular-highlight"
            />
            <ellipse cx="52" cy="108" rx="6.5" ry="3.8" fill={palette.cheek} opacity="0.4" />
            <ellipse cx="108" cy="108" rx="6.5" ry="3.8" fill={palette.cheek} opacity="0.4" />
          </>
        )}

        {isPixel && (
          <g data-pulse-layer="body">
            {/* Cute antenna */}
            <line x1="80" y1="24" x2="80" y2="42" stroke={palette.bodyDeep} strokeWidth="4.5" strokeLinecap="round" />
            <circle cx="80" cy="20" r="8" fill={palette.accent} stroke="#FFFFFF" strokeOpacity="0.65" strokeWidth="1.5" />
            {/* Side ear-pods */}
            <rect x="24" y="76" width="12" height="24" rx="6" fill={palette.bodyDeep} />
            <rect x="124" y="76" width="12" height="24" rx="6" fill={palette.bodyDeep} />
            {/* Rounded retro head */}
            <rect
              x="34"
              y="42"
              width="92"
              height="82"
              rx="22"
              fill={`url(#${bodyGradId})`}
              stroke={`url(#${rimGradId})`}
              strokeWidth="1.8"
            />
            {/* Inner glowing face visor */}
            <rect
              x="44"
              y="55"
              width="72"
              height="56"
              rx="14"
              fill={`url(#${screenGradId})`}
              stroke="#FFFFFF"
              strokeOpacity="0.22"
              strokeWidth="1.2"
            />
            {/* Tiny cute feet */}
            <rect x="55" y="123" width="16" height="12" rx="6" fill={palette.bodyDeep} />
            <rect x="89" y="123" width="16" height="12" rx="6" fill={palette.bodyDeep} />
            <rect
              x="46"
              y="47"
              width="34"
              height="7"
              rx="3.5"
              fill={`url(#${specGradId})`}
              data-pulse-layer="specular-highlight"
            />
            <ellipse cx="55" cy="98" rx="5.5" ry="3.2" fill={palette.cheek} opacity="0.45" />
            <ellipse cx="105" cy="98" rx="5.5" ry="3.2" fill={palette.cheek} opacity="0.45" />
          </g>
        )}

        {/* Facial expressions adapted per semantic state */}
        {isPaused ? (
          <g className="pulse-mascot__eyes" data-pulse-layer="paused-eyes">
            <path
              d={`M ${leftEyeX - 7} ${eyeY + 1} Q ${leftEyeX} ${eyeY + 6} ${leftEyeX + 7} ${eyeY + 1}`}
              stroke={featureColor}
              strokeWidth="3.2"
              strokeLinecap="round"
            />
            <path
              d={`M ${rightEyeX - 7} ${eyeY + 1} Q ${rightEyeX} ${eyeY + 6} ${rightEyeX + 7} ${eyeY + 1}`}
              stroke={featureColor}
              strokeWidth="3.2"
              strokeLinecap="round"
            />
          </g>
        ) : state === 'celebrating' ? (
          <g className="pulse-mascot__eyes" data-pulse-layer="celebrating-eyes">
            <path
              d={`M ${leftEyeX - 7} ${eyeY + 2} Q ${leftEyeX} ${eyeY - 7} ${leftEyeX + 7} ${eyeY + 2}`}
              stroke={featureColor}
              strokeWidth="3.4"
              strokeLinecap="round"
            />
            <path
              d={`M ${rightEyeX - 7} ${eyeY + 2} Q ${rightEyeX} ${eyeY - 7} ${rightEyeX + 7} ${eyeY + 2}`}
              stroke={featureColor}
              strokeWidth="3.4"
              strokeLinecap="round"
            />
          </g>
        ) : (
          <g className="pulse-mascot__eyes pulse-avatar__eyes-blink" data-pulse-layer="eyes">
            {isPixel ? (
              <>
                <rect
                  x={leftEyeX - 4.5 + gazeShiftX}
                  y={eyeY - 7 + gazeShiftY}
                  width="9"
                  height="14"
                  rx="4.5"
                  fill={featureColor}
                />
                <rect
                  x={rightEyeX - 4.5 + gazeShiftX}
                  y={eyeY - 7 + gazeShiftY}
                  width="9"
                  height="14"
                  rx="4.5"
                  fill={featureColor}
                />
              </>
            ) : (
              <>
                <ellipse
                  cx={leftEyeX + gazeShiftX}
                  cy={eyeY + gazeShiftY}
                  rx="5.2"
                  ry={eyeRy}
                  fill={featureColor}
                  transform={`rotate(-5 ${leftEyeX + gazeShiftX} ${eyeY + gazeShiftY})`}
                />
                <ellipse
                  cx={rightEyeX + gazeShiftX}
                  cy={eyeY + gazeShiftY}
                  rx="5.2"
                  ry={eyeRy}
                  fill={featureColor}
                  transform={`rotate(-5 ${rightEyeX + gazeShiftX} ${eyeY + gazeShiftY})`}
                />
                <circle
                  cx={leftEyeX + gazeShiftX - 1.5}
                  cy={eyeY + gazeShiftY - 3.2}
                  r="1.8"
                  fill="#FFFFFF"
                  opacity="0.8"
                />
                <circle
                  cx={rightEyeX + gazeShiftX - 1.5}
                  cy={eyeY + gazeShiftY - 3.2}
                  r="1.8"
                  fill="#FFFFFF"
                  opacity="0.8"
                />
              </>
            )}
          </g>
        )}

        {/* Optional eyewear override on mascots */}
        {eyewear === 'round' && (
          <g data-pulse-layer="eyewear">
            <circle cx={leftEyeX} cy={eyeY} r="13" fill="#FFFFFF" fillOpacity="0.16" stroke={featureColor} strokeWidth="2.6" />
            <circle cx={rightEyeX} cy={eyeY} r="13" fill="#FFFFFF" fillOpacity="0.16" stroke={featureColor} strokeWidth="2.6" />
            <line x1={leftEyeX + 13} y1={eyeY} x2={rightEyeX - 13} y2={eyeY} stroke={featureColor} strokeWidth="2.4" />
          </g>
        )}
        {eyewear === 'shades' && (
          <g data-pulse-layer="eyewear">
            <rect x={leftEyeX - 14} y={eyeY - 9} width="26" height="18" rx="6" fill="#1D1E26" />
            <rect x={rightEyeX - 12} y={eyeY - 9} width="26" height="18" rx="6" fill="#1D1E26" />
            <line x1={leftEyeX + 12} y1={eyeY - 3} x2={rightEyeX - 12} y2={eyeY - 3} stroke="#1D1E26" strokeWidth="3.4" />
          </g>
        )}
        {eyewear === 'tinted' && (
          <g data-pulse-layer="eyewear">
            <circle cx={leftEyeX} cy={eyeY} r="13" fill="#231D2C" fillOpacity="0.85" stroke="#17131E" strokeWidth="2" />
            <circle cx={rightEyeX} cy={eyeY} r="13" fill="#231D2C" fillOpacity="0.85" stroke="#17131E" strokeWidth="2" />
            <line x1={leftEyeX + 13} y1={eyeY} x2={rightEyeX - 13} y2={eyeY} stroke="#17131E" strokeWidth="2.6" />
          </g>
        )}
        {eyewear === 'monocle' && (
          <g data-pulse-layer="eyewear">
            <circle cx={rightEyeX} cy={eyeY} r="12.5" fill="#FFFFFF" fillOpacity="0.18" stroke={featureColor} strokeWidth="2.6" />
            <path d={`M ${rightEyeX + 11} ${eyeY + 5} Q ${rightEyeX + 17} ${eyeY + 18} ${rightEyeX + 12} ${eyeY + 29}`} stroke={featureColor} strokeWidth="2" strokeLinecap="round" fill="none" />
          </g>
        )}

        {/* Mouth */}
        <g className="pulse-mascot__mouth" data-pulse-layer="mouth">
          {isSpeaking ? (
            <ellipse
              cx="80"
              cy={mouthY}
              rx="5.4"
              ry={mouthOpenRy}
              fill={featureColor}
              opacity="0.86"
            />
          ) : state === 'needs_approval' ? (
            <circle cx="80" cy={mouthY} r="3.4" stroke={featureColor} strokeWidth="2.5" fill="none" />
          ) : state === 'celebrating' ? (
            <path
              d={`M 71 ${mouthY - 2} Q 80 ${mouthY + 10} 89 ${mouthY - 2}`}
              stroke={featureColor}
              strokeWidth="3.1"
              strokeLinecap="round"
            />
          ) : isPaused ? (
            <path
              d={`M 75 ${mouthY} Q 80 ${mouthY + 2.5} 85 ${mouthY}`}
              stroke={featureColor}
              strokeWidth="2.4"
              strokeLinecap="round"
              opacity="0.7"
            />
          ) : (
            <path
              d={`M 74 ${mouthY - 1} Q 80 ${mouthY + 5} 86 ${mouthY - 1}`}
              stroke={featureColor}
              strokeWidth="2.8"
              strokeLinecap="round"
            />
          )}
        </g>

        {/* Optional accessory on mascots */}
        {accessory === 'bowtie' && (
          <g data-pulse-layer="accessory">
            <path d="M 80 132 L 60 123 C 56 127, 56 137, 60 141 Z" fill="#262730" />
            <path d="M 80 132 L 100 123 C 104 127, 104 137, 100 141 Z" fill="#262730" />
            <rect x="75.5" y="127.5" width="9" height="9" rx="3" fill="#363846" />
          </g>
        )}
        {accessory === 'beret' && !isPixel && (
          <g data-pulse-layer="accessory">
            <path d="M 48 44 C 44 28, 66 20, 88 22 C 108 24, 118 35, 112 46 C 98 40, 66 41, 48 44 Z" fill="#262834" />
          </g>
        )}
        {accessory === 'sprout' && (
          <g data-pulse-layer="accessory">
            <path d="M 80 34 Q 80 22 81 16" stroke="#4F8E47" strokeWidth="3.2" strokeLinecap="round" />
            <path d="M 80 18 C 70 8, 59 12, 62 21 C 65 27, 75 24, 80 18 Z" fill="#7ED174" />
            <path d="M 81 17 C 90 7, 101 11, 98 20 C 95 26, 86 23, 81 17 Z" fill="#99DF8C" />
          </g>
        )}
        {accessory === 'halo' && (
          <g data-pulse-layer="accessory">
            <circle cx="80" cy="14" r="9" fill="#F5DF7B" stroke="#FFFFFF" strokeOpacity="0.7" strokeWidth="1.4" />
          </g>
        )}
        {accessory === 'headphones' && !isPixel && (
          <g data-pulse-layer="accessory">
            <path d="M 30 92 C 30 34, 130 34, 130 92" stroke="#262730" strokeWidth="5.2" strokeLinecap="round" fill="none" />
            <rect x="21" y="82" width="11" height="22" rx="5.5" fill="#23242C" />
            <rect x="128" y="82" width="11" height="22" rx="5.5" fill="#23242C" />
          </g>
        )}
      </g>

      {/* Orchestrating orbital indicators */}
      {state === 'orchestrating' && (
        <g className="pulse-mascot__satellites" data-pulse-layer="orbit-satellites">
          <circle cx="80" cy="14" r="4.2" fill={palette.bodyTop} stroke={palette.rimEnd} strokeWidth="1.1" />
          <circle cx="142" cy="102" r="3.4" fill={palette.accent} opacity="0.88" />
          <circle cx="18" cy="102" r="3" fill={palette.rimEnd} opacity="0.82" />
        </g>
      )}

      {/* Celebrating sparkles */}
      {state === 'celebrating' && (
        <g className="pulse-mascot__sparks" data-pulse-layer="celebration-sparks">
          <circle cx="30" cy="34" r="3" fill={palette.bodyTop} />
          <circle cx="132" cy="30" r="3.4" fill="#F2D07D" />
          <circle cx="140" cy="82" r="2.8" fill={palette.accent} />
          <circle cx="20" cy="88" r="2.8" fill={palette.rimEnd} />
          <circle cx="118" cy="134" r="3" fill={palette.bodyTop} />
        </g>
      )}
    </svg>
  )
}
