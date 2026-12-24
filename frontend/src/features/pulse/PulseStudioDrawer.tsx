import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
} from 'react'
import { motion } from 'motion/react'
import { Link, useInRouterContext } from 'react-router-dom'
import { isKeyboardCaptureEvent } from '../keybindings/keyboardCapture'
import type { ApiClient } from '../../api/client'
import { listProjects, type Project } from '../../api/projects'
import {
  PULSE_SESSION_PERMISSION_MODES,
  PULSE_TRAIT_BOUNDS,
  deletePulse,
  deletePulseMemory,
  getPulse,
  getPulseSoul,
  listPulseMemories,
  listPulseObjectives,
  parseSessionPermissionMode,
  syncPulseSoul,
  updatePulse,
  updatePulseSoul,
  type PulseAuditEvent,
  type PulseInstance,
  type PulseMascotFamily,
  type PulseMemoryEntry,
  type PulseObjective,
  type PulseSessionPermissionMode,
  type PulseTraitKey,
  type UpdatePulseInput,
} from '../../api/pulses'
import { CreatePulseModal } from './CreatePulseModal'
import { usePulseLive } from './PulseLiveContext'
import { PulseObjectivesPanel } from './PulseObjectivesPanel'
import { useTheme, type ThemeAccent } from '../../app/ThemeContext'
import { useUserPreferences } from '../../app/UserPreferencesContext'
import {
  AVATAR_COLOR_PALETTES,
  DEFAULT_MASCOT_PRESET,
  DEFAULT_ORB_PRESET,
  DEFAULT_PLUSH_PRESET,
  PULSE_AVATAR_ACCESSORIES,
  PULSE_AVATAR_COLORS,
  PULSE_AVATAR_EYEWEAR,
  PULSE_AVATAR_EYE_STYLES,
  PULSE_AVATAR_SHAPES,
  PULSE_MASCOT_PRESETS,
  PULSE_ORB_PRESETS,
  PULSE_PLUSH_PRESETS,
  PulseAvatar,
  SHAPE_SPECS,
  isMascotPreset,
  isOrbPreset,
  isPlushPreset,
  parsePulseAvatarConfig,
  resolveOrbStyle,
  resolvePulseAvatarIdentity,
  type MascotPreset,
  type OrbPreset,
  type PlushPreset,
  type PulseAvatarAccessory,
  type PulseAvatarColorId,
  type PulseAvatarConfig,
  type PulseAvatarEyeStyle,
  type PulseAvatarEyewear,
  type PulseAvatarPreset,
  type PulseAvatarShape,
} from '../../components/PulseAvatar'
import {
  LANGUAGE_PRESETS,
  MAX_PREFERRED_LANGUAGE_LENGTH,
  useI18n,
  type TranslationKey,
} from '../../i18n'
import { ORIN_SPRING_SHEET, motionTransition } from '../../styles/motion'
import './pulseStudio.css'

export type PulseStudioTab = 'identity' | 'personality' | 'objectives' | 'soul'
type CustomizerTab = 'shape' | 'eyes' | 'eyewear' | 'accessory'

export type PulseStudioDrawerProps = {
  isOpen: boolean
  client: ApiClient
  pulse: PulseInstance | null
  initialTab?: PulseStudioTab
  onClose: () => void
  onPulseUpdated?: (updated: PulseInstance) => void
  onPulseDeleted?: (pulseId: string) => void
  onSelectPulse?: (pulseId: string) => void
  onStartVoice?: (pulse: PulseInstance) => void
}

export type PulsePersonalityPresetId = 'balanced' | 'warm' | 'analytical' | 'direct' | 'playful'

export type PulsePersonalityPreset = {
  readonly id: PulsePersonalityPresetId
  readonly labelKey: TranslationKey
  readonly traits: Readonly<Record<PulseTraitKey, number>>
}

export const PULSE_PERSONALITY_PRESETS: ReadonlyArray<PulsePersonalityPreset> = [
  {
    id: 'balanced',
    labelKey: 'pulse.studio.presets.balanced',
    traits: {
      warmth: 0.72,
      humor: 0.55,
      sarcasm: 0.30,
      formality: 0.25,
      verbosity: 0.45,
      candor: 0.75,
      energy: 0.60,
    },
  },
  {
    id: 'warm',
    labelKey: 'pulse.studio.presets.warm',
    traits: {
      warmth: 0.90,
      humor: 0.65,
      sarcasm: 0.15,
      formality: 0.20,
      verbosity: 0.55,
      candor: 0.65,
      energy: 0.70,
    },
  },
  {
    id: 'analytical',
    labelKey: 'pulse.studio.presets.analytical',
    traits: {
      warmth: 0.45,
      humor: 0.25,
      sarcasm: 0.10,
      formality: 0.72,
      verbosity: 0.68,
      candor: 0.88,
      energy: 0.45,
    },
  },
  {
    id: 'direct',
    labelKey: 'pulse.studio.presets.direct',
    traits: {
      warmth: 0.48,
      humor: 0.25,
      sarcasm: 0.15,
      formality: 0.40,
      verbosity: 0.22,
      candor: 0.92,
      energy: 0.55,
    },
  },
  {
    id: 'playful',
    labelKey: 'pulse.studio.presets.playful',
    traits: {
      warmth: 0.82,
      humor: 0.85,
      sarcasm: 0.55,
      formality: 0.12,
      verbosity: 0.42,
      candor: 0.68,
      energy: 0.85,
    },
  },
] as const

const TRAIT_ORDER: ReadonlyArray<PulseTraitKey> = [
  'warmth',
  'humor',
  'sarcasm',
  'formality',
  'verbosity',
  'candor',
  'energy',
]

const ACCENT_OPTIONS: ReadonlyArray<{ id: ThemeAccent; labelKey: TranslationKey }> = [
  { id: 'violet', labelKey: 'settings.general.accents.violet' },
  { id: 'sapphire', labelKey: 'settings.general.accents.sapphire' },
  { id: 'emerald', labelKey: 'settings.general.accents.emerald' },
  { id: 'amber', labelKey: 'settings.general.accents.amber' },
  { id: 'rose', labelKey: 'settings.general.accents.rose' },
  { id: 'mono', labelKey: 'settings.general.accents.mono' },
]

type ActivityPaceId = 'light' | 'balanced' | 'intensive'

const ACTIVITY_PACES: ReadonlyArray<{
  id: ActivityPaceId
  budget: number
  labelKey: TranslationKey
}> = [
  { id: 'light', budget: 100_000, labelKey: 'settings.pulse.paceLight' },
  { id: 'balanced', budget: 250_000, labelKey: 'settings.pulse.paceBalanced' },
  { id: 'intensive', budget: 600_000, labelKey: 'settings.pulse.paceIntensive' },
]

const AUTONOMY_LEVELS: ReadonlyArray<{
  level: number
  nameKey: TranslationKey
  descriptionKey: TranslationKey
}> = [
  { level: 0, nameKey: 'pulse.autonomy.level0.name', descriptionKey: 'pulse.autonomy.level0.description' },
  { level: 1, nameKey: 'pulse.autonomy.level1.name', descriptionKey: 'pulse.autonomy.level1.description' },
  { level: 2, nameKey: 'pulse.autonomy.level2.name', descriptionKey: 'pulse.autonomy.level2.description' },
  { level: 3, nameKey: 'pulse.autonomy.level3.name', descriptionKey: 'pulse.autonomy.level3.description' },
  { level: 4, nameKey: 'pulse.autonomy.level4.name', descriptionKey: 'pulse.autonomy.level4.description' },
]

const BOND_STAGE_KEYS: Readonly<Record<string, TranslationKey>> = {
  new: 'pulse.studio.bondStages.new',
  acquaintance: 'pulse.studio.bondStages.acquaintance',
  buddy: 'pulse.studio.bondStages.buddy',
  close_friend: 'pulse.studio.bondStages.close_friend',
  confidant: 'pulse.studio.bondStages.confidant',
  partner: 'pulse.studio.bondStages.partner',
}

const PLUSH_COPY: Readonly<
  Record<PlushPreset, { nameKey: TranslationKey; descKey: TranslationKey }>
> = {
  cloud: { nameKey: 'pulse.plush.cloud.name', descKey: 'pulse.plush.cloud.description' },
  star: { nameKey: 'pulse.plush.star.name', descKey: 'pulse.plush.star.description' },
  drop: { nameKey: 'pulse.plush.drop.name', descKey: 'pulse.plush.drop.description' },
  heart: { nameKey: 'pulse.plush.heart.name', descKey: 'pulse.plush.heart.description' },
  frog: { nameKey: 'pulse.plush.frog.name', descKey: 'pulse.plush.frog.description' },
  pebble: { nameKey: 'pulse.plush.pebble.name', descKey: 'pulse.plush.pebble.description' },
  flame: { nameKey: 'pulse.plush.flame.name', descKey: 'pulse.plush.flame.description' },
  bunny: { nameKey: 'pulse.plush.bunny.name', descKey: 'pulse.plush.bunny.description' },
}

const ORB_COPY: Readonly<Record<OrbPreset, { nameKey: TranslationKey; descKey: TranslationKey }>> = {
  aura: { nameKey: 'pulse.orbs.aura.name', descKey: 'pulse.orbs.aura.description' },
  prism: { nameKey: 'pulse.orbs.prism.name', descKey: 'pulse.orbs.prism.description' },
  solar: { nameKey: 'pulse.orbs.solar.name', descKey: 'pulse.orbs.solar.description' },
  nebula: { nameKey: 'pulse.orbs.nebula.name', descKey: 'pulse.orbs.nebula.description' },
  monolith: { nameKey: 'pulse.orbs.monolith.name', descKey: 'pulse.orbs.monolith.description' },
}

const MASCOT_COPY: Readonly<
  Record<MascotPreset, { nameKey: TranslationKey; descKey: TranslationKey }>
> = {
  orin_glass: {
    nameKey: 'pulse.mascots.orin_glass.name',
    descKey: 'pulse.mascots.orin_glass.description',
  },
  orin_soft_3d: {
    nameKey: 'pulse.mascots.orin_soft_3d.name',
    descKey: 'pulse.mascots.orin_soft_3d.description',
  },
  spark_spirit: {
    nameKey: 'pulse.mascots.spark_spirit.name',
    descKey: 'pulse.mascots.spark_spirit.description',
  },
  pixel_companion: {
    nameKey: 'pulse.mascots.pixel_companion.name',
    descKey: 'pulse.mascots.pixel_companion.description',
  },
}

const TRAIT_COPY: Readonly<
  Record<PulseTraitKey, { nameKey: TranslationKey; descKey: TranslationKey }>
> = {
  warmth: {
    nameKey: 'pulse.studio.traits.warmth.name',
    descKey: 'pulse.studio.traits.warmth.description',
  },
  humor: {
    nameKey: 'pulse.studio.traits.humor.name',
    descKey: 'pulse.studio.traits.humor.description',
  },
  sarcasm: {
    nameKey: 'pulse.studio.traits.sarcasm.name',
    descKey: 'pulse.studio.traits.sarcasm.description',
  },
  formality: {
    nameKey: 'pulse.studio.traits.formality.name',
    descKey: 'pulse.studio.traits.formality.description',
  },
  verbosity: {
    nameKey: 'pulse.studio.traits.verbosity.name',
    descKey: 'pulse.studio.traits.verbosity.description',
  },
  candor: {
    nameKey: 'pulse.studio.traits.candor.name',
    descKey: 'pulse.studio.traits.candor.description',
  },
  energy: {
    nameKey: 'pulse.studio.traits.energy.name',
    descKey: 'pulse.studio.traits.energy.description',
  },
}

const INHERIT_LANGUAGE_VALUE = '__inherit__'
const CUSTOM_LANGUAGE_VALUE = '__custom__'
const NON_AUTO_LANGUAGE_PRESETS = LANGUAGE_PRESETS.filter((preset) => preset.code !== 'auto')

function clampTraitValue(key: PulseTraitKey, raw: unknown): number {
  const bound = PULSE_TRAIT_BOUNDS[key]
  const parsed = typeof raw === 'number' && Number.isFinite(raw) ? raw : bound.defaultValue
  const clamped = Math.max(bound.min, Math.min(bound.max, parsed))
  return Math.round(clamped * 100) / 100
}

function normalizeTraits(raw: Record<string, number> | undefined): Record<PulseTraitKey, number> {
  return {
    warmth: clampTraitValue('warmth', raw?.warmth),
    humor: clampTraitValue('humor', raw?.humor),
    sarcasm: clampTraitValue('sarcasm', raw?.sarcasm),
    formality: clampTraitValue('formality', raw?.formality),
    verbosity: clampTraitValue('verbosity', raw?.verbosity),
    candor: clampTraitValue('candor', raw?.candor),
    energy: clampTraitValue('energy', raw?.energy),
  }
}

function resolveAccentFromConfig(config: Record<string, unknown> | undefined): ThemeAccent {
  const value = config?.accent
  if (
    value === 'violet' ||
    value === 'sapphire' ||
    value === 'emerald' ||
    value === 'amber' ||
    value === 'rose' ||
    value === 'mono'
  ) {
    return value
  }
  return 'violet'
}

function resolvePaceFromBudget(budget: number): ActivityPaceId {
  if (budget <= 150_000) return 'light'
  if (budget >= 450_000) return 'intensive'
  return 'balanced'
}

function resolveQuietHours(quietHours: Record<string, unknown> | null): {
  enabled: boolean
  start: string
  end: string
} {
  if (!quietHours || typeof quietHours !== 'object') {
    return { enabled: false, start: '22:00', end: '08:00' }
  }
  const start = typeof quietHours.start === 'string' && quietHours.start ? quietHours.start : '22:00'
  const end = typeof quietHours.end === 'string' && quietHours.end ? quietHours.end : '08:00'
  const enabled =
    typeof quietHours.enabled === 'boolean'
      ? quietHours.enabled
      : Boolean(quietHours.start && quietHours.end)
  return { enabled, start, end }
}

function resolveLanguageDraft(responseLanguage: string | null): {
  selectValue: string
  customValue: string
} {
  if (!responseLanguage || !responseLanguage.trim()) {
    return { selectValue: INHERIT_LANGUAGE_VALUE, customValue: '' }
  }
  const trimmed = responseLanguage.trim()
  if (trimmed === 'auto') {
    return { selectValue: 'auto', customValue: '' }
  }
  if (NON_AUTO_LANGUAGE_PRESETS.some((preset) => preset.code === trimmed)) {
    return { selectValue: trimmed, customValue: '' }
  }
  return { selectValue: CUSTOM_LANGUAGE_VALUE, customValue: trimmed }
}

function traitsMatchPreset(
  traits: Record<PulseTraitKey, number>,
  preset: PulsePersonalityPreset,
): boolean {
  return TRAIT_ORDER.every((key) => Math.abs(traits[key] - preset.traits[key]) < 0.005)
}

function dispatchPulseUpdated(pulseId: string, extra?: Record<string, unknown>): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(
    new CustomEvent('orin:pulse-updated', {
      detail: { pulse_id: pulseId, ...extra },
    }),
  )
}

type SaveFeedback =
  | { kind: 'idle' }
  | { kind: 'saved'; message: string }
  | { kind: 'error'; message: string }

function DiscordShortcutLink({ onNavigate }: { onNavigate: () => void }) {
  const { t } = useI18n()
  const inRouter = useInRouterContext()

  if (inRouter) {
    return (
      <Link
        to="/settings/channels-mobile#discord"
        className="orin-glass-button pulse-studio__discord-link"
        data-testid="pulse-studio-discord-shortcut"
        onClick={onNavigate}
      >
        {t('pulse.studio.discordShortcutButton')}
      </Link>
    )
  }

  return (
    <a
      href="/settings/channels-mobile#discord"
      className="orin-glass-button pulse-studio__discord-link"
      data-testid="pulse-studio-discord-shortcut"
      onClick={(event) => {
        event.preventDefault()
        onNavigate()
      }}
    >
      {t('pulse.studio.discordShortcutButton')}
    </a>
  )
}

function PulseManageHistoryLink({
  pulseId,
  isPrimary,
  onNavigate,
}: {
  pulseId: string
  isPrimary: boolean
  onNavigate: () => void
}) {
  const { t } = useI18n()
  const inRouter = useInRouterContext()
  const target = isPrimary ? '/pulse/manage' : `/pulse/${encodeURIComponent(pulseId)}/manage`

  if (inRouter) {
    return (
      <Link
        to={target}
        className="pulse-studio__manage-link"
        data-testid="pulse-studio-manage-link"
        onClick={onNavigate}
      >
        <span className="pulse-studio__manage-link-copy">
          <span className="pulse-studio__manage-link-title">
            {t('pulse.studio.manageHistoryLink')}
          </span>
          <span className="pulse-studio__manage-link-hint">
            {t('pulse.studio.manageHistoryHint')}
          </span>
        </span>
        <svg
          width="14"
          height="14"
          viewBox="0 0 16 16"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.6"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="M6 3.5 10.5 8 6 12.5" />
        </svg>
      </Link>
    )
  }

  return (
    <a
      href={target}
      className="pulse-studio__manage-link"
      data-testid="pulse-studio-manage-link"
      onClick={(event) => {
        event.preventDefault()
        onNavigate()
      }}
    >
      <span className="pulse-studio__manage-link-copy">
        <span className="pulse-studio__manage-link-title">
          {t('pulse.studio.manageHistoryLink')}
        </span>
        <span className="pulse-studio__manage-link-hint">
          {t('pulse.studio.manageHistoryHint')}
        </span>
      </span>
      <svg
        width="14"
        height="14"
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
      >
        <path d="M6 3.5 10.5 8 6 12.5" />
      </svg>
    </a>
  )
}

type PulseStudioSheetProps = {
  client: ApiClient
  pulse: PulseInstance
  initialTab: PulseStudioTab
  onClose: () => void
  onPulseUpdated?: (updated: PulseInstance) => void
  onPulseDeleted?: (pulseId: string) => void
  onSelectPulse?: (pulseId: string) => void
  onStartVoice?: (pulse: PulseInstance) => void
}

function PulseStudioSheet({
  client,
  pulse,
  initialTab,
  onClose,
  onPulseUpdated,
  onPulseDeleted,
  onSelectPulse,
  onStartVoice,
}: PulseStudioSheetProps) {
  const { t } = useI18n()
  const { reduceMotion } = useTheme()
  const { resolvedExperienceMode } = useUserPreferences()
  const { pulses: livePulses, upsertPulseLocal } = usePulseLive()
  const isDeveloper = resolvedExperienceMode === 'developer'

  const panelRef = useRef<HTMLElement | null>(null)
  const previousFocusRef = useRef<HTMLElement | null>(null)
  const [hoveredGalleryPreset, setHoveredGalleryPreset] = useState<string | null>(null)

  const initialIdentity = resolvePulseAvatarIdentity(
    pulse.mascot_family,
    pulse.mascot_preset,
    pulse.mascot_config,
  )
  const initialLang = resolveLanguageDraft(pulse.response_language)
  const initialQuiet = resolveQuietHours(pulse.quiet_hours)

  const [activeTab, setActiveTab] = useState<PulseStudioTab>(initialTab)

  // Identity draft
  const [draftFamily, setDraftFamily] = useState<PulseMascotFamily>(initialIdentity.family)
  const [draftPreset, setDraftPreset] = useState<PulseAvatarPreset>(initialIdentity.preset)
  const [draftAccent, setDraftAccent] = useState<ThemeAccent>(() =>
    resolveAccentFromConfig(pulse.mascot_config),
  )
  const [draftAvatarConfig, setDraftAvatarConfig] = useState<PulseAvatarConfig>(() =>
    parsePulseAvatarConfig(pulse.mascot_config),
  )
  const [customizerTab, setCustomizerTab] = useState<CustomizerTab>('shape')
  const [draftDisplayName, setDraftDisplayName] = useState<string>(pulse.display_name || '')
  const [draftNickname, setDraftNickname] = useState<string>(pulse.user_nickname ?? '')
  const [draftRoleSummary, setDraftRoleSummary] = useState<string>(pulse.role_summary ?? '')
  const [languageSelect, setLanguageSelect] = useState<string>(initialLang.selectValue)
  const [customLanguage, setCustomLanguage] = useState<string>(initialLang.customValue)
  const [draftScopedProjectIds, setDraftScopedProjectIds] = useState<string[]>(
    pulse.scoped_project_ids ?? [],
  )
  const [availableProjects, setAvailableProjects] = useState<Project[]>([])

  // Personality & Rhythm draft
  const [draftTraits, setDraftTraits] = useState<Record<PulseTraitKey, number>>(() =>
    normalizeTraits(pulse.traits),
  )
  const [draftStyleNotes, setDraftStyleNotes] = useState<string[]>(pulse.style_notes ?? [])
  const [newNoteText, setNewNoteText] = useState<string>('')
  const [draftAutonomy, setDraftAutonomy] = useState<number>(pulse.autonomy_level)
  // undefined = not touched here, so saving another field never writes back an older mode.
  const [draftSessionMode, setDraftSessionMode] = useState<
    PulseSessionPermissionMode | null | undefined
  >(undefined)
  const [draftDailyBudget, setDraftDailyBudget] = useState<number>(pulse.daily_token_budget)
  const [draftQuietEnabled, setDraftQuietEnabled] = useState<boolean>(initialQuiet.enabled)
  const [draftQuietStart, setDraftQuietStart] = useState<string>(initialQuiet.start)
  const [draftQuietEnd, setDraftQuietEnd] = useState<string>(initialQuiet.end)

  // Save & Delete states
  const [isSaving, setIsSaving] = useState<boolean>(false)
  const [saveFeedback, setSaveFeedback] = useState<SaveFeedback>({ kind: 'idle' })
  const [deleteConfirmOpen, setDeleteConfirmOpen] = useState<boolean>(false)
  const [isDeleting, setIsDeleting] = useState<boolean>(false)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [statusUpdating, setStatusUpdating] = useState<boolean>(false)
  const [currentStatus, setCurrentStatus] = useState<PulseInstance['status']>(pulse.status)
  const [createModalOpen, setCreateModalOpen] = useState<boolean>(false)

  // Objectives tab state (loaded lazily)
  const [objectives, setObjectives] = useState<PulseObjective[]>([])
  const [objectivesLoadedPulseId, setObjectivesLoadedPulseId] = useState<string | null>(null)
  const isObjectivesLoading =
    activeTab === 'objectives' && objectivesLoadedPulseId !== pulse.pulse_id

  // SOUL.md, Memories & Audit states
  const [soulLoadedKey, setSoulLoadedKey] = useState<string | null>(null)
  const [soulContent, setSoulContent] = useState<string>('')
  const [soulPath, setSoulPath] = useState<string>(pulse.soul_markdown_path ?? '')
  const [soulClamped, setSoulClamped] = useState<boolean>(false)
  const [soulSaving, setSoulSaving] = useState<boolean>(false)
  const [soulSyncing, setSoulSyncing] = useState<boolean>(false)
  const [soulFeedback, setSoulFeedback] = useState<SaveFeedback>({ kind: 'idle' })

  const [memories, setMemories] = useState<PulseMemoryEntry[]>([])
  const [deletingMemoryId, setDeletingMemoryId] = useState<string | null>(null)
  const [memoryError, setMemoryError] = useState<string | null>(null)

  const [auditEvents, setAuditEvents] = useState<PulseAuditEvent[]>([])

  const restoreFocus = useCallback(() => {
    const target = previousFocusRef.current
    previousFocusRef.current = null
    if (target && target.isConnected) {
      target.focus()
    }
  }, [])

  const handleClose = useCallback(() => {
    restoreFocus()
    onClose()
  }, [onClose, restoreFocus])

  // Capture triggering element focus on mount, focus dialog, restore on unmount
  useEffect(() => {
    const prev = document.activeElement instanceof HTMLElement ? document.activeElement : null
    if (prev && !panelRef.current?.contains(prev)) {
      previousFocusRef.current = prev
    }
    panelRef.current?.focus()
    return () => {
      const target = previousFocusRef.current
      previousFocusRef.current = null
      if (target && target.isConnected) {
        target.focus()
      }
    }
  }, [])

  // Close on Escape (stopPropagation so parent overlays do not react simultaneously)
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (isKeyboardCaptureEvent(event)) return
      if (event.key !== 'Escape') return
      event.preventDefault()
      event.stopPropagation()
      handleClose()
    }
    window.addEventListener('keydown', handleKeyDown, true)
    return () => {
      window.removeEventListener('keydown', handleKeyDown, true)
    }
  }, [handleClose])

  // Load projects for specialist Pulses (fail-open)
  useEffect(() => {
    if (pulse.is_primary) return
    let active = true
    listProjects(client)
      .then((res) => {
        if (!active) return
        setAvailableProjects(res.items.filter((item) => !item.archived_at))
      })
      .catch(() => {
        if (!active) return
        setAvailableProjects([])
      })
    return () => {
      active = false
    }
  }, [client, pulse.is_primary, pulse.pulse_id])

  // Load SOUL.md, Memories, and (in Developer Mode) Cycle Audit Log when SOUL tab opens
  const soulFetchKey = `${pulse.pulse_id}:${isDeveloper ? 'dev' : 'std'}`
  const isSoulLoading = activeTab === 'soul' && soulLoadedKey !== soulFetchKey

  useEffect(() => {
    if (activeTab !== 'soul') return
    let active = true
    const controller = new AbortController()

    const soulPromise = getPulseSoul(client, pulse.pulse_id, controller.signal)
      .then((doc) => {
        if (!active) return
        setSoulContent(doc.content)
        setSoulPath(doc.path || pulse.soul_markdown_path || '')
      })
      .catch(() => {
        if (!active) return
        setSoulFeedback({ kind: 'error', message: t('common.errors.loadFailed') })
      })

    const memoriesPromise = listPulseMemories(client, pulse.pulse_id, { signal: controller.signal })
      .then((res) => {
        if (!active) return
        setMemories(res.items)
        setMemoryError(null)
      })
      .catch(() => {
        if (!active) return
        setMemories([])
      })

    const auditPromise = isDeveloper
      ? getPulse(client, pulse.pulse_id, { includeAudit: true, signal: controller.signal })
          .then((detail) => {
            if (!active) return
            setAuditEvents(detail.audit_events)
          })
          .catch(() => {
            if (!active) return
            setAuditEvents([])
          })
      : Promise.resolve()

    void Promise.allSettled([soulPromise, memoriesPromise, auditPromise]).then(() => {
      if (!active) return
      setSoulLoadedKey(soulFetchKey)
    })

    return () => {
      active = false
      controller.abort()
    }
  }, [activeTab, client, isDeveloper, pulse.pulse_id, pulse.soul_markdown_path, soulFetchKey, t])

  const syncDraftFromPulse = useCallback((updated: PulseInstance) => {
    const resolved = resolvePulseAvatarIdentity(
      updated.mascot_family,
      updated.mascot_preset,
      updated.mascot_config,
    )
    const lang = resolveLanguageDraft(updated.response_language)
    const quiet = resolveQuietHours(updated.quiet_hours)

    setDraftFamily(resolved.family)
    setDraftPreset(resolved.preset)
    setDraftAccent(resolveAccentFromConfig(updated.mascot_config))
    setDraftAvatarConfig(parsePulseAvatarConfig(updated.mascot_config))
    setDraftDisplayName(updated.display_name || '')
    setDraftNickname(updated.user_nickname ?? '')
    setDraftRoleSummary(updated.role_summary ?? '')
    setLanguageSelect(lang.selectValue)
    setCustomLanguage(lang.customValue)
    setDraftScopedProjectIds(updated.scoped_project_ids ?? [])
    setDraftTraits(normalizeTraits(updated.traits))
    setDraftStyleNotes(updated.style_notes ?? [])
    setDraftAutonomy(updated.autonomy_level)
    setDraftSessionMode(undefined)
    setDraftDailyBudget(updated.daily_token_budget)
    setDraftQuietEnabled(quiet.enabled)
    setDraftQuietStart(quiet.start)
    setDraftQuietEnd(quiet.end)
    if (updated.soul_markdown_path) {
      setSoulPath(updated.soul_markdown_path)
    }
  }, [])

  const resolvedTitle = draftDisplayName.trim() || pulse.display_name || t('pulse.aria.defaultName')
  const bondStageKey: TranslationKey =
    BOND_STAGE_KEYS[pulse.bond_stage] ?? 'pulse.studio.bondStages.buddy'
  const activePace = useMemo(() => resolvePaceFromBudget(draftDailyBudget), [draftDailyBudget])

  function handleSelectFamily(nextFamily: PulseMascotFamily) {
    setDraftFamily(nextFamily)
    if (nextFamily === 'plush' && !isPlushPreset(draftPreset)) {
      setDraftPreset(DEFAULT_PLUSH_PRESET)
    } else if (nextFamily === 'orb' && !isOrbPreset(draftPreset)) {
      setDraftPreset(DEFAULT_ORB_PRESET)
    } else if (nextFamily === 'mascot' && !isMascotPreset(draftPreset)) {
      setDraftPreset(DEFAULT_MASCOT_PRESET)
    }
    if (nextFamily === 'mascot' && (customizerTab === 'shape' || customizerTab === 'eyes')) {
      setCustomizerTab('eyewear')
    }
    setSaveFeedback({ kind: 'idle' })
  }

  function handleSelectPreset(nextPreset: PulseAvatarPreset) {
    setDraftPreset(nextPreset)
    // Selecting a curated preset adopts its signature look cleanly as a starting point
    setDraftAvatarConfig({})
    setSaveFeedback({ kind: 'idle' })
  }

  function updateAvatarPart(partial: Partial<PulseAvatarConfig>) {
    setDraftAvatarConfig((prev) => ({ ...prev, ...partial }))
    setSaveFeedback({ kind: 'idle' })
  }

  const effectiveOrbStyle = useMemo(
    () =>
      resolveOrbStyle(
        isOrbPreset(draftPreset) ? draftPreset : DEFAULT_ORB_PRESET,
        draftAvatarConfig,
      ),
    [draftPreset, draftAvatarConfig],
  )

  function handleApplyPersonalityPreset(preset: PulsePersonalityPreset) {
    setDraftTraits(normalizeTraits({ ...preset.traits }))
    setSaveFeedback({ kind: 'idle' })
  }

  function handleTraitChange(key: PulseTraitKey, rawValue: string) {
    const parsed = Number.parseFloat(rawValue)
    const clamped = clampTraitValue(key, parsed)
    setDraftTraits((prev) => ({ ...prev, [key]: clamped }))
    setSaveFeedback({ kind: 'idle' })
  }

  function handleAddStyleNote() {
    const cleaned = newNoteText.trim()
    if (!cleaned) return
    setDraftStyleNotes((prev) => [...prev, cleaned])
    setNewNoteText('')
    setSaveFeedback({ kind: 'idle' })
  }

  function handleStyleNoteKeyDown(event: ReactKeyboardEvent<HTMLInputElement>) {
    if (event.key !== 'Enter') return
    event.preventDefault()
    handleAddStyleNote()
  }

  function handleRemoveStyleNote(index: number) {
    setDraftStyleNotes((prev) => prev.filter((_, idx) => idx !== index))
    setSaveFeedback({ kind: 'idle' })
  }

  function handleToggleProject(projectId: string) {
    setDraftScopedProjectIds((prev) =>
      prev.includes(projectId) ? prev.filter((id) => id !== projectId) : [...prev, projectId],
    )
    setSaveFeedback({ kind: 'idle' })
  }

  function resolveResponseLanguageForPatch(): string | null {
    if (languageSelect === INHERIT_LANGUAGE_VALUE) return null
    if (languageSelect === CUSTOM_LANGUAGE_VALUE) {
      const cleaned = customLanguage.trim()
      return cleaned.length > 0 ? cleaned.slice(0, MAX_PREFERRED_LANGUAGE_LENGTH) : null
    }
    return languageSelect
  }

  async function handleSaveChanges() {
    if (isSaving) return
    setIsSaving(true)
    setSaveFeedback({ kind: 'idle' })

    const patch: UpdatePulseInput = {
      display_name: draftDisplayName.trim() || pulse.display_name,
      user_nickname: draftNickname.trim() || null,
      role_summary: draftRoleSummary.trim() || null,
      response_language: resolveResponseLanguageForPatch(),
      mascot_family: draftFamily,
      mascot_preset: draftPreset,
      mascot_config: {
        ...(pulse.mascot_config ?? {}),
        accent: draftAccent,
        ...(draftAvatarConfig.shape ? { shape: draftAvatarConfig.shape } : {}),
        ...(draftAvatarConfig.eyes ? { eyes: draftAvatarConfig.eyes } : {}),
        ...(draftAvatarConfig.eyewear ? { eyewear: draftAvatarConfig.eyewear } : {}),
        ...(draftAvatarConfig.accessory ? { accessory: draftAvatarConfig.accessory } : {}),
        ...(draftAvatarConfig.color ? { color: draftAvatarConfig.color } : {}),
      },
      traits: normalizeTraits(draftTraits),
      style_notes: draftStyleNotes,
      autonomy_level: draftAutonomy,
      ...(draftSessionMode === undefined ? {} : { session_permission_mode: draftSessionMode }),
      daily_token_budget: Math.max(10_000, Math.round(draftDailyBudget)),
      quiet_hours: {
        enabled: draftQuietEnabled,
        start: draftQuietStart,
        end: draftQuietEnd,
      },
      ...(pulse.is_primary ? {} : { scoped_project_ids: draftScopedProjectIds }),
    }

    try {
      const updated = await updatePulse(client, pulse.pulse_id, patch)
      syncDraftFromPulse(updated)
      onPulseUpdated?.(updated)
      dispatchPulseUpdated(updated.pulse_id)
      setSaveFeedback({ kind: 'saved', message: t('pulse.studio.saved') })
    } catch {
      setSaveFeedback({ kind: 'error', message: t('settings.pulse.saveFailed') })
    } finally {
      setIsSaving(false)
    }
  }

  async function handleConfirmDelete() {
    if (pulse.is_primary || isDeleting) return
    setIsDeleting(true)
    setDeleteError(null)
    try {
      await deletePulse(client, pulse.pulse_id)
      dispatchPulseUpdated(pulse.pulse_id, { deleted: true })
      onPulseDeleted?.(pulse.pulse_id)
      handleClose()
    } catch {
      setDeleteError(t('common.errors.saveFailed'))
      setIsDeleting(false)
    }
  }

  async function handleSaveSoul() {
    if (soulSaving) return
    setSoulSaving(true)
    setSoulFeedback({ kind: 'idle' })
    setSoulClamped(false)
    try {
      const result = await updatePulseSoul(client, pulse.pulse_id, soulContent)
      setSoulContent(result.soul.content)
      if (result.soul.path) setSoulPath(result.soul.path)
      setSoulClamped(result.soul.clamped === true)
      syncDraftFromPulse(result.pulse)
      onPulseUpdated?.(result.pulse)
      dispatchPulseUpdated(result.pulse.pulse_id)
      setSoulFeedback({ kind: 'saved', message: t('pulse.studio.soulSaved') })
    } catch {
      setSoulFeedback({ kind: 'error', message: t('common.errors.saveFailed') })
    } finally {
      setSoulSaving(false)
    }
  }

  async function handleSyncSoul() {
    if (soulSyncing) return
    setSoulSyncing(true)
    setSoulFeedback({ kind: 'idle' })
    setSoulClamped(false)
    try {
      const syncedPulse = await syncPulseSoul(client, pulse.pulse_id)
      syncDraftFromPulse(syncedPulse)
      onPulseUpdated?.(syncedPulse)
      dispatchPulseUpdated(syncedPulse.pulse_id)
      try {
        const refreshedDoc = await getPulseSoul(client, pulse.pulse_id)
        setSoulContent(refreshedDoc.content)
        if (refreshedDoc.path) setSoulPath(refreshedDoc.path)
      } catch {
        // Keep current editor content if secondary document read fails
      }
      setSoulFeedback({ kind: 'saved', message: t('pulse.studio.soulSynced') })
    } catch {
      setSoulFeedback({ kind: 'error', message: t('common.errors.loadFailed') })
    } finally {
      setSoulSyncing(false)
    }
  }

  async function handleForgetMemory(memoryId: string) {
    if (deletingMemoryId) return
    setDeletingMemoryId(memoryId)
    setMemoryError(null)
    try {
      await deletePulseMemory(client, pulse.pulse_id, memoryId)
      setMemories((prev) => prev.filter((item) => item.memory_id !== memoryId))
    } catch {
      setMemoryError(t('common.errors.saveFailed'))
    } finally {
      setDeletingMemoryId(null)
    }
  }

  useEffect(() => {
    if (activeTab !== 'objectives') return
    if (objectivesLoadedPulseId === pulse.pulse_id) return
    const controller = new AbortController()
    let active = true

    listPulseObjectives(client, { pulseId: pulse.pulse_id, signal: controller.signal })
      .then((items) => {
        if (!active || controller.signal.aborted) return
        setObjectives(items)
        setObjectivesLoadedPulseId(pulse.pulse_id)
      })
      .catch(() => {
        if (!active || controller.signal.aborted) return
        setObjectives([])
        setObjectivesLoadedPulseId(pulse.pulse_id)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [activeTab, client, objectivesLoadedPulseId, pulse.pulse_id])

  async function handleTogglePulseStatus() {
    if (statusUpdating) return
    const nextStatus = currentStatus === 'paused' ? 'active' : 'paused'
    setStatusUpdating(true)
    setSaveFeedback({ kind: 'idle' })
    try {
      const updated = await updatePulse(client, pulse.pulse_id, { status: nextStatus })
      setCurrentStatus(updated.status)
      upsertPulseLocal(updated)
      onPulseUpdated?.(updated)
      dispatchPulseUpdated(updated.pulse_id)
    } catch {
      setSaveFeedback({ kind: 'error', message: t('settings.pulse.saveFailed') })
    } finally {
      setStatusUpdating(false)
    }
  }

  async function handleQuickAutonomyChange(nextLevel: number) {
    if (nextLevel === draftAutonomy) return
    const previous = draftAutonomy
    setDraftAutonomy(nextLevel)
    setSaveFeedback({ kind: 'idle' })
    try {
      const updated = await updatePulse(client, pulse.pulse_id, { autonomy_level: nextLevel })
      upsertPulseLocal(updated)
      onPulseUpdated?.(updated)
      dispatchPulseUpdated(updated.pulse_id)
    } catch {
      setDraftAutonomy(previous)
      setSaveFeedback({ kind: 'error', message: t('settings.pulse.saveFailed') })
    }
  }

  function handlePulseCreated(created: PulseInstance) {
    upsertPulseLocal(created)
    setCreateModalOpen(false)
    onSelectPulse?.(created.pulse_id)
  }

  function handleBackdropClick(event: ReactMouseEvent<HTMLDivElement>) {
    if (event.target === event.currentTarget) {
      handleClose()
    }
  }

  return (
    <div
      className="pulse-studio-backdrop"
      data-testid="pulse-studio-backdrop"
      onClick={handleBackdropClick}
    >
      <motion.aside
        ref={panelRef}
        tabIndex={-1}
        className="pulse-studio orin-glass-sheet"
        role="dialog"
        aria-modal="true"
        aria-labelledby="pulse-studio-title"
        data-testid="pulse-studio-drawer"
        initial={reduceMotion ? false : { opacity: 0, x: 28 }}
        animate={{ opacity: 1, x: 0 }}
        transition={motionTransition(ORIN_SPRING_SHEET, reduceMotion)}
      >
        <header className="pulse-studio__header">
          <div className="pulse-studio__identity">
            <PulseAvatar
              family={draftFamily}
              preset={draftPreset}
              config={draftAvatarConfig}
              state="idle"
              size={40}
              decorative
            />
            <div className="pulse-studio__title-group">
              <div className="pulse-studio__title-row">
                <h2 id="pulse-studio-title" className="pulse-studio__title">
                  {resolvedTitle}
                </h2>
                <span className="pulse-studio__badge pulse-studio__badge--accent">
                  {pulse.is_primary
                    ? t('pulse.workspace.primaryBadge')
                    : t('pulse.workspace.specialistBadge')}
                </span>
                <span className="pulse-studio__badge" data-testid="pulse-studio-bond-badge">
                  {t(bondStageKey)}
                </span>
              </div>
              <p className="pulse-studio__subtitle">
                {t('pulse.studio.subtitle', { name: resolvedTitle })}
              </p>
            </div>
          </div>

          <div className="pulse-studio__header-actions">
            {onStartVoice && (
              <button
                type="button"
                className="orin-glass-button orin-glass-button--primary"
                data-testid="pulse-studio-voice-button"
                onClick={() => onStartVoice(pulse)}
              >
                <svg
                  width="15"
                  height="15"
                  viewBox="0 0 24 24"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="2"
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  aria-hidden="true"
                >
                  <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z" />
                  <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
                  <line x1="12" x2="12" y1="19" y2="22" />
                </svg>
                <span>{t('pulse.studio.talkByVoice')}</span>
              </button>
            )}
            <button
              type="button"
              className="pulse-studio__close-btn"
              data-testid="close-pulse-studio-drawer"
              aria-label={t('common.a11y.closeDialog')}
              title={t('common.actions.close')}
              onClick={handleClose}
            >
              <svg
                width="16"
                height="16"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="2"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <line x1="18" y1="6" x2="6" y2="18" />
                <line x1="6" y1="6" x2="18" y2="18" />
              </svg>
            </button>
          </div>
        </header>

        <nav
          className="pulse-studio__tabs"
          role="tablist"
          aria-label={t('pulse.studio.title')}
        >
          <button
            type="button"
            role="tab"
            id="pulse-studio-tab-btn-identity"
            aria-selected={activeTab === 'identity'}
            aria-controls="pulse-studio-panel-identity"
            data-testid="pulse-studio-tab-identity"
            className={`pulse-studio__tab${activeTab === 'identity' ? ' is-active' : ''}`}
            onClick={() => setActiveTab('identity')}
          >
            {t('pulse.studio.tabIdentity')}
          </button>
          <button
            type="button"
            role="tab"
            id="pulse-studio-tab-btn-personality"
            aria-selected={activeTab === 'personality'}
            aria-controls="pulse-studio-panel-personality"
            data-testid="pulse-studio-tab-personality"
            className={`pulse-studio__tab${activeTab === 'personality' ? ' is-active' : ''}`}
            onClick={() => setActiveTab('personality')}
          >
            {t('pulse.studio.tabPersonality')}
          </button>
          <button
            type="button"
            role="tab"
            id="pulse-studio-tab-btn-objectives"
            aria-selected={activeTab === 'objectives'}
            aria-controls="pulse-studio-panel-objectives"
            data-testid="pulse-studio-tab-objectives"
            className={`pulse-studio__tab${activeTab === 'objectives' ? ' is-active' : ''}`}
            onClick={() => setActiveTab('objectives')}
          >
            {t('pulse.studio.tabObjectives')}
          </button>
          <button
            type="button"
            role="tab"
            id="pulse-studio-tab-btn-soul"
            aria-selected={activeTab === 'soul'}
            aria-controls="pulse-studio-panel-soul"
            data-testid="pulse-studio-tab-soul"
            className={`pulse-studio__tab${activeTab === 'soul' ? ' is-active' : ''}`}
            onClick={() => setActiveTab('soul')}
          >
            {t('pulse.studio.tabSoul')}
          </button>
        </nav>

        <div className="pulse-studio__body">
          {activeTab === 'identity' && (
            <div
              id="pulse-studio-panel-identity"
              role="tabpanel"
              aria-labelledby="pulse-studio-tab-btn-identity"
              data-testid="pulse-studio-panel-identity"
              className="pulse-studio__body-inner"
            >
              <section
                className="pulse-studio__section pulse-studio__quick-controls"
                data-testid="pulse-studio-quick-controls"
              >
                <div className="pulse-studio__quick-row">
                  <div className="pulse-studio__quick-item">
                    <span className="pulse-studio__label">{t('pulse.studio.quickStatusLabel')}</span>
                    <button
                      type="button"
                      className="orin-glass-button pulse-studio__small-btn"
                      data-testid="pulse-studio-toggle-status"
                      disabled={statusUpdating}
                      onClick={() => void handleTogglePulseStatus()}
                    >
                      {currentStatus === 'paused'
                        ? t('pulse.workspace.resume')
                        : t('pulse.workspace.pause')}
                    </button>
                  </div>
                  <div className="pulse-studio__quick-item pulse-studio__quick-item--grow">
                    <label
                      htmlFor="pulse-studio-quick-autonomy"
                      className="pulse-studio__label"
                    >
                      {t('pulse.studio.quickAutonomyLabel')}
                    </label>
                    <select
                      id="pulse-studio-quick-autonomy"
                      className="pulse-studio__select"
                      data-testid="pulse-studio-quick-autonomy"
                      value={draftAutonomy}
                      onChange={(event) => {
                        const next = Number.parseInt(event.target.value, 10)
                        if (Number.isFinite(next)) {
                          void handleQuickAutonomyChange(next)
                        }
                      }}
                    >
                      {AUTONOMY_LEVELS.map((item) => (
                        <option key={item.level} value={item.level}>
                          {t(item.nameKey)}
                        </option>
                      ))}
                    </select>
                  </div>
                </div>

                {(livePulses.length > 0 || onSelectPulse) && (
                  <div className="pulse-studio__switcher" data-testid="pulse-studio-switcher">
                    <div className="pulse-studio__switcher-head">
                      <span className="pulse-studio__label">
                        {t('pulse.studio.companionsTitle')}
                      </span>
                      <button
                        type="button"
                        className="orin-glass-button pulse-studio__small-btn"
                        data-testid="pulse-studio-new-pulse-button"
                        onClick={() => setCreateModalOpen(true)}
                      >
                        {t('pulse.workspace.newPulse')}
                      </button>
                    </div>
                    {livePulses.length > 1 && (
                      <div className="pulse-studio__switcher-pills" role="list">
                        {livePulses.map((item) => {
                          const isCurrent = item.pulse_id === pulse.pulse_id
                          const itemIdentity = resolvePulseAvatarIdentity(
                            item.mascot_family,
                            item.mascot_preset,
                          )
                          return (
                            <button
                              key={item.pulse_id}
                              type="button"
                              role="listitem"
                              data-testid={`pulse-studio-switch-${item.pulse_id}`}
                              aria-current={isCurrent ? 'true' : undefined}
                              className={`pulse-studio__switcher-pill${
                                isCurrent ? ' is-active' : ''
                              }`}
                              onClick={() => {
                                if (!isCurrent) {
                                  onSelectPulse?.(item.pulse_id)
                                }
                              }}
                            >
                              <PulseAvatar
                                family={itemIdentity.family}
                                preset={itemIdentity.preset}
                                config={item.mascot_config}
                                size={20}
                                reducedMotion
                                decorative
                              />
                              <span>{item.display_name}</span>
                            </button>
                          )
                        })}
                      </div>
                    )}
                  </div>
                )}
              </section>
              <section className="pulse-studio__section">
                <div className="pulse-studio__preview-stage">
                  <PulseAvatar
                    family={draftFamily}
                    preset={draftPreset}
                    config={draftAvatarConfig}
                    state="idle"
                    size={88}
                    name={resolvedTitle}
                    testId="pulse-studio-preview-avatar"
                  />
                  <div
                    className="pulse-studio__family-grid"
                    role="group"
                    aria-label={t('settings.pulseVoice.avatarStyleLabel')}
                  >
                    <button
                      type="button"
                      data-testid="pulse-studio-family-plush"
                      aria-pressed={draftFamily === 'plush'}
                      className={`pulse-studio__family-btn${draftFamily === 'plush' ? ' is-active' : ''}`}
                      onClick={() => handleSelectFamily('plush')}
                    >
                      <span className="pulse-studio__family-name">{t('pulse.family.plush')}</span>
                      <span className="pulse-studio__family-desc">
                        {t('pulse.family.plushDescription')}
                      </span>
                    </button>
                    <button
                      type="button"
                      data-testid="pulse-studio-family-orb"
                      aria-pressed={draftFamily === 'orb'}
                      className={`pulse-studio__family-btn${draftFamily === 'orb' ? ' is-active' : ''}`}
                      onClick={() => handleSelectFamily('orb')}
                    >
                      <span className="pulse-studio__family-name">
                        {t('pulse.family.classics')} · {t('pulse.family.orb')}
                      </span>
                      <span className="pulse-studio__family-desc">
                        {t('pulse.family.orbDescription')}
                      </span>
                    </button>
                    <button
                      type="button"
                      data-testid="pulse-studio-family-mascot"
                      aria-pressed={draftFamily === 'mascot'}
                      className={`pulse-studio__family-btn${draftFamily === 'mascot' ? ' is-active' : ''}`}
                      onClick={() => handleSelectFamily('mascot')}
                    >
                      <span className="pulse-studio__family-name">
                        {t('pulse.family.classics')} · {t('pulse.family.mascot')}
                      </span>
                      <span className="pulse-studio__family-desc">
                        {t('pulse.family.mascotDescription')}
                      </span>
                    </button>
                  </div>
                </div>

                <div className="pulse-studio__avatar-gallery">
                  {draftFamily === 'plush'
                    ? PULSE_PLUSH_PRESETS.map((preset) => {
                        const active = draftPreset === preset
                        const tileActive = active || hoveredGalleryPreset === preset
                        const copy = PLUSH_COPY[preset]
                        return (
                          <button
                            key={preset}
                            type="button"
                            data-testid={`pulse-studio-preset-${preset}`}
                            aria-pressed={active}
                            className={`pulse-studio__avatar-card${active ? ' is-active' : ''}`}
                            onMouseEnter={() => setHoveredGalleryPreset(preset)}
                            onMouseLeave={() =>
                              setHoveredGalleryPreset((cur) => (cur === preset ? null : cur))
                            }
                            onFocus={() => setHoveredGalleryPreset(preset)}
                            onBlur={() =>
                              setHoveredGalleryPreset((cur) => (cur === preset ? null : cur))
                            }
                            onClick={() => handleSelectPreset(preset)}
                          >
                            <PulseAvatar
                              family="plush"
                              preset={preset}
                              state="idle"
                              size={52}
                              reducedMotion={tileActive ? undefined : true}
                              decorative
                            />
                            <span className="pulse-studio__avatar-name">{t(copy.nameKey)}</span>
                            <span className="pulse-studio__avatar-desc">{t(copy.descKey)}</span>
                          </button>
                        )
                      })
                    : draftFamily === 'orb'
                    ? PULSE_ORB_PRESETS.map((preset) => {
                        const active = draftPreset === preset
                        const tileActive = active || hoveredGalleryPreset === preset
                        const copy = ORB_COPY[preset]
                        return (
                          <button
                            key={preset}
                            type="button"
                            data-testid={`pulse-studio-preset-${preset}`}
                            aria-pressed={active}
                            className={`pulse-studio__avatar-card${active ? ' is-active' : ''}`}
                            onMouseEnter={() => setHoveredGalleryPreset(preset)}
                            onMouseLeave={() =>
                              setHoveredGalleryPreset((cur) => (cur === preset ? null : cur))
                            }
                            onFocus={() => setHoveredGalleryPreset(preset)}
                            onBlur={() =>
                              setHoveredGalleryPreset((cur) => (cur === preset ? null : cur))
                            }
                            onClick={() => handleSelectPreset(preset)}
                          >
                            <PulseAvatar
                              family="orb"
                              preset={preset}
                              state="idle"
                              size={44}
                              reducedMotion={tileActive ? undefined : true}
                              decorative
                            />
                            <span className="pulse-studio__avatar-name">{t(copy.nameKey)}</span>
                            <span className="pulse-studio__avatar-desc">{t(copy.descKey)}</span>
                          </button>
                        )
                      })
                    : PULSE_MASCOT_PRESETS.map((preset) => {
                        const active = draftPreset === preset
                        const tileActive = active || hoveredGalleryPreset === preset
                        const copy = MASCOT_COPY[preset]
                        return (
                          <button
                            key={preset}
                            type="button"
                            data-testid={`pulse-studio-preset-${preset}`}
                            aria-pressed={active}
                            className={`pulse-studio__avatar-card${active ? ' is-active' : ''}`}
                            onMouseEnter={() => setHoveredGalleryPreset(preset)}
                            onMouseLeave={() =>
                              setHoveredGalleryPreset((cur) => (cur === preset ? null : cur))
                            }
                            onFocus={() => setHoveredGalleryPreset(preset)}
                            onBlur={() =>
                              setHoveredGalleryPreset((cur) => (cur === preset ? null : cur))
                            }
                            onClick={() => handleSelectPreset(preset)}
                          >
                            <PulseAvatar
                              family="mascot"
                              preset={preset}
                              state="idle"
                              size={44}
                              reducedMotion={tileActive ? undefined : true}
                              decorative
                            />
                            <span className="pulse-studio__avatar-name">{t(copy.nameKey)}</span>
                            <span className="pulse-studio__avatar-desc">{t(copy.descKey)}</span>
                          </button>
                        )
                      })}
                </div>

                {draftFamily !== 'plush' && (
                <div className="pulse-studio__customizer" data-testid="pulse-studio-customizer">
                  <div className="pulse-studio__customizer-head">
                    <span className="pulse-studio__label">{t('pulse.customizer.title')}</span>
                    <div
                      className="pulse-studio__customizer-tabs"
                      role="tablist"
                      aria-label={t('pulse.customizer.title')}
                    >
                      {(draftFamily === 'orb'
                        ? (['shape', 'eyes', 'eyewear', 'accessory'] as const)
                        : (['eyewear', 'accessory'] as const)
                      ).map((tab) => {
                        const active = customizerTab === tab
                        const labelKey = `pulse.customizer.tabs.${tab}` as TranslationKey
                        return (
                          <button
                            key={tab}
                            type="button"
                            role="tab"
                            aria-selected={active}
                            data-testid={`pulse-customizer-tab-${tab}`}
                            className={`pulse-studio__customizer-tab${active ? ' is-active' : ''}`}
                            onClick={() => setCustomizerTab(tab)}
                          >
                            {t(labelKey)}
                          </button>
                        )
                      })}
                    </div>
                  </div>

                  {draftFamily === 'orb' && customizerTab === 'shape' && (
                    <div className="pulse-studio__shape-grid" data-testid="pulse-customizer-shapes">
                      {PULSE_AVATAR_SHAPES.map((shapeId: PulseAvatarShape) => {
                        const active = effectiveOrbStyle.shape === shapeId
                        const labelKey = `pulse.customizer.shapes.${shapeId}` as TranslationKey
                        const spec = SHAPE_SPECS[shapeId]
                        return (
                          <button
                            key={shapeId}
                            type="button"
                            data-testid={`pulse-customizer-shape-${shapeId}`}
                            aria-pressed={active}
                            title={t(labelKey)}
                            className={`pulse-studio__part-tile${active ? ' is-active' : ''}`}
                            onClick={() => updateAvatarPart({ shape: shapeId })}
                          >
                            <svg
                              width="34"
                              height="34"
                              viewBox="0 0 120 120"
                              fill="none"
                              aria-hidden="true"
                            >
                              <path d={spec.path} fill="currentColor" opacity="0.88" />
                            </svg>
                            <span className="pulse-studio__part-label">{t(labelKey)}</span>
                          </button>
                        )
                      })}
                    </div>
                  )}

                  {draftFamily === 'orb' && customizerTab === 'eyes' && (
                    <div className="pulse-studio__part-grid" data-testid="pulse-customizer-eyes">
                      {PULSE_AVATAR_EYE_STYLES.map((eyeId: PulseAvatarEyeStyle) => {
                        const active = effectiveOrbStyle.eyes === eyeId
                        const labelKey = `pulse.customizer.eyes.${eyeId}` as TranslationKey
                        return (
                          <button
                            key={eyeId}
                            type="button"
                            data-testid={`pulse-customizer-eyes-${eyeId}`}
                            aria-pressed={active}
                            className={`pulse-studio__part-tile${active ? ' is-active' : ''}`}
                            onClick={() => updateAvatarPart({ eyes: eyeId })}
                          >
                            <PulseAvatar
                              family="orb"
                              preset={isOrbPreset(draftPreset) ? draftPreset : DEFAULT_ORB_PRESET}
                              config={{
                                ...effectiveOrbStyle,
                                eyes: eyeId,
                                eyewear: 'none',
                              }}
                              size={38}
                              reducedMotion
                              decorative
                            />
                            <span className="pulse-studio__part-label">{t(labelKey)}</span>
                          </button>
                        )
                      })}
                    </div>
                  )}

                  {customizerTab === 'eyewear' && (
                    <div className="pulse-studio__part-grid" data-testid="pulse-customizer-eyewear">
                      {PULSE_AVATAR_EYEWEAR.map((wearId: PulseAvatarEyewear) => {
                        const active =
                          (draftFamily === 'orb'
                            ? effectiveOrbStyle.eyewear
                            : (draftAvatarConfig.eyewear ?? 'none')) === wearId
                        const labelKey = `pulse.customizer.eyewear.${wearId}` as TranslationKey
                        return (
                          <button
                            key={wearId}
                            type="button"
                            data-testid={`pulse-customizer-eyewear-${wearId}`}
                            aria-pressed={active}
                            className={`pulse-studio__part-tile${active ? ' is-active' : ''}`}
                            onClick={() => updateAvatarPart({ eyewear: wearId })}
                          >
                            <PulseAvatar
                              family={draftFamily}
                              preset={draftPreset}
                              config={{
                                ...(draftFamily === 'orb' ? effectiveOrbStyle : draftAvatarConfig),
                                eyewear: wearId,
                              }}
                              size={38}
                              reducedMotion
                              decorative
                            />
                            <span className="pulse-studio__part-label">{t(labelKey)}</span>
                          </button>
                        )
                      })}
                    </div>
                  )}

                  {customizerTab === 'accessory' && (
                    <div className="pulse-studio__part-grid" data-testid="pulse-customizer-accessories">
                      {PULSE_AVATAR_ACCESSORIES.map((accId: PulseAvatarAccessory) => {
                        const active =
                          (draftFamily === 'orb'
                            ? effectiveOrbStyle.accessory
                            : (draftAvatarConfig.accessory ?? 'none')) === accId
                        const labelKey = `pulse.customizer.accessories.${accId}` as TranslationKey
                        return (
                          <button
                            key={accId}
                            type="button"
                            data-testid={`pulse-customizer-accessory-${accId}`}
                            aria-pressed={active}
                            className={`pulse-studio__part-tile${active ? ' is-active' : ''}`}
                            onClick={() => updateAvatarPart({ accessory: accId })}
                          >
                            <PulseAvatar
                              family={draftFamily}
                              preset={draftPreset}
                              config={{
                                ...(draftFamily === 'orb' ? effectiveOrbStyle : draftAvatarConfig),
                                accessory: accId,
                              }}
                              size={38}
                              reducedMotion
                              decorative
                            />
                            <span className="pulse-studio__part-label">{t(labelKey)}</span>
                          </button>
                        )
                      })}
                    </div>
                  )}

                  <div
                    className="pulse-studio__color-dock"
                    role="group"
                    aria-label={t('pulse.customizer.colorLabel')}
                    data-testid="pulse-customizer-colors"
                  >
                    {PULSE_AVATAR_COLORS.map((colorId: PulseAvatarColorId) => {
                      const active =
                        (draftFamily === 'orb'
                          ? effectiveOrbStyle.color
                          : draftAvatarConfig.color) === colorId
                      const labelKey = `pulse.customizer.colors.${colorId}` as TranslationKey
                      const swatch = AVATAR_COLOR_PALETTES[colorId].swatch
                      return (
                        <button
                          key={colorId}
                          type="button"
                          data-testid={`pulse-customizer-color-${colorId}`}
                          aria-pressed={active}
                          aria-label={t(labelKey)}
                          title={t(labelKey)}
                          className={`pulse-studio__color-dot${active ? ' is-active' : ''}`}
                          onClick={() => updateAvatarPart({ color: colorId })}
                        >
                          <span
                            className="pulse-studio__color-dot-fill"
                            style={{ backgroundColor: swatch }}
                            aria-hidden="true"
                          />
                        </button>
                      )
                    })}
                  </div>
                </div>
                )}

                <div className="pulse-studio__field">
                  <span className="pulse-studio__label">{t('pulse.studio.accentLabel')}</span>
                  <div
                    className="pulse-studio__accent-list"
                    role="group"
                    aria-label={t('pulse.studio.accentLabel')}
                  >
                    {ACCENT_OPTIONS.map((option) => {
                      const active = draftAccent === option.id
                      return (
                        <button
                          key={option.id}
                          type="button"
                          data-testid={`pulse-studio-accent-${option.id}`}
                          aria-pressed={active}
                          className={`pulse-studio__accent-btn${active ? ' is-active' : ''}`}
                          onClick={() => {
                            setDraftAccent(option.id)
                            setSaveFeedback({ kind: 'idle' })
                          }}
                        >
                          <span
                            className={`preferences-accent-swatch__dot is-${option.id}`}
                            aria-hidden="true"
                          />
                          <span>{t(option.labelKey)}</span>
                        </button>
                      )
                    })}
                  </div>
                </div>
              </section>

              <section className="pulse-studio__section">
                <div className="pulse-studio__field-grid">
                  <div className="pulse-studio__field">
                    <label htmlFor="pulse-studio-display-name" className="pulse-studio__label">
                      {t('pulse.studio.displayNameLabel')}
                    </label>
                    <input
                      id="pulse-studio-display-name"
                      type="text"
                      className="pulse-studio__input"
                      data-testid="pulse-studio-name-input"
                      value={draftDisplayName}
                      maxLength={80}
                      onChange={(event) => {
                        setDraftDisplayName(event.target.value)
                        setSaveFeedback({ kind: 'idle' })
                      }}
                    />
                  </div>

                  <div className="pulse-studio__field">
                    <label htmlFor="pulse-studio-nickname" className="pulse-studio__label">
                      {t('pulse.studio.nicknameLabel')}
                    </label>
                    <input
                      id="pulse-studio-nickname"
                      type="text"
                      className="pulse-studio__input"
                      data-testid="pulse-studio-nickname-input"
                      value={draftNickname}
                      maxLength={60}
                      onChange={(event) => {
                        setDraftNickname(event.target.value)
                        setSaveFeedback({ kind: 'idle' })
                      }}
                    />
                  </div>
                </div>

                <div className="pulse-studio__field">
                  <label htmlFor="pulse-studio-role-summary" className="pulse-studio__label">
                    {t('pulse.studio.roleSummaryLabel')}
                  </label>
                  <input
                    id="pulse-studio-role-summary"
                    type="text"
                    className="pulse-studio__input"
                    data-testid="pulse-studio-role-input"
                    value={draftRoleSummary}
                    maxLength={240}
                    onChange={(event) => {
                      setDraftRoleSummary(event.target.value)
                      setSaveFeedback({ kind: 'idle' })
                    }}
                  />
                </div>

                <div className="pulse-studio__field">
                  <label htmlFor="pulse-studio-language" className="pulse-studio__label">
                    {t('pulse.studio.languageLabel')}
                  </label>
                  <select
                    id="pulse-studio-language"
                    className="pulse-studio__select"
                    data-testid="pulse-studio-language-select"
                    value={languageSelect}
                    onChange={(event) => {
                      const next = event.target.value
                      setLanguageSelect(next)
                      setSaveFeedback({ kind: 'idle' })
                    }}
                  >
                    <option value={INHERIT_LANGUAGE_VALUE}>
                      {t('pulse.studio.inheritLanguage')}
                    </option>
                    <option value="auto">{t('common.language.autoMatch')}</option>
                    {NON_AUTO_LANGUAGE_PRESETS.map((preset) => (
                      <option key={preset.code} value={preset.code}>
                        {preset.nativeLabel}
                      </option>
                    ))}
                    <option value={CUSTOM_LANGUAGE_VALUE}>{t('common.status.custom')}</option>
                  </select>

                  {languageSelect === CUSTOM_LANGUAGE_VALUE && (
                    <>
                      <input
                        type="text"
                        className="pulse-studio__input"
                        data-testid="pulse-studio-custom-language-input"
                        aria-label={t('pulse.studio.languageLabel')}
                        placeholder={t('common.language.customPlaceholder')}
                        maxLength={MAX_PREFERRED_LANGUAGE_LENGTH}
                        value={customLanguage}
                        onChange={(event) => {
                          setCustomLanguage(event.target.value)
                          setSaveFeedback({ kind: 'idle' })
                        }}
                      />
                      <p className="pulse-studio__hint">{t('common.language.customHint')}</p>
                    </>
                  )}
                </div>
              </section>

              {!pulse.is_primary && availableProjects.length > 0 && (
                <section className="pulse-studio__section">
                  <div className="pulse-studio__section-head">
                    <h3 className="pulse-studio__section-title">
                      {t('pulse.studio.scopedProjectsLabel')}
                    </h3>
                    <p className="pulse-studio__section-desc">
                      {t('pulse.create.allProjectsHint')}
                    </p>
                  </div>
                  <div className="pulse-studio__project-chips">
                    {availableProjects.map((project) => {
                      const selected = draftScopedProjectIds.includes(project.project_id)
                      return (
                        <button
                          key={project.project_id}
                          type="button"
                          data-testid={`pulse-studio-project-${project.project_id}`}
                          aria-pressed={selected}
                          className={`pulse-studio__chip${selected ? ' is-active' : ''}`}
                          onClick={() => handleToggleProject(project.project_id)}
                        >
                          {project.name}
                        </button>
                      )
                    })}
                  </div>
                </section>
              )}

              {pulse.is_primary ? (
                <p
                  className="pulse-studio__primary-note"
                  data-testid="pulse-studio-primary-cannot-delete"
                >
                  {t('pulse.studio.primaryCannotDelete')}
                </p>
              ) : (
                <section className="pulse-studio__danger-zone">
                  {!deleteConfirmOpen ? (
                    <button
                      type="button"
                      className="pulse-studio__danger-btn"
                      data-testid="pulse-studio-delete-button"
                      onClick={() => {
                        setDeleteError(null)
                        setDeleteConfirmOpen(true)
                      }}
                    >
                      {t('pulse.studio.deletePulse')}
                    </button>
                  ) : (
                    <div data-testid="pulse-studio-delete-confirm-box">
                      <h3 className="pulse-studio__section-title">
                        {t('pulse.studio.deleteConfirmTitle', { name: resolvedTitle })}
                      </h3>
                      <p className="pulse-studio__section-desc">
                        {t('pulse.studio.deleteConfirmBody')}
                      </p>
                      <div className="pulse-studio__action-row">
                        <button
                          type="button"
                          className="pulse-studio__danger-btn pulse-studio__danger-btn--solid"
                          data-testid="pulse-studio-delete-confirm"
                          disabled={isDeleting}
                          onClick={() => void handleConfirmDelete()}
                        >
                          {t('pulse.studio.deleteConfirmButton')}
                        </button>
                        <button
                          type="button"
                          className="orin-glass-button"
                          data-testid="pulse-studio-delete-cancel"
                          disabled={isDeleting}
                          onClick={() => {
                            setDeleteConfirmOpen(false)
                            setDeleteError(null)
                          }}
                        >
                          {t('common.actions.cancel')}
                        </button>
                      </div>
                      {deleteError && (
                        <p className="pulse-studio__notice pulse-studio__notice--error" role="alert">
                          {deleteError}
                        </p>
                      )}
                    </div>
                  )}
                </section>
              )}
            </div>
          )}

          {activeTab === 'personality' && (
            <div
              id="pulse-studio-panel-personality"
              role="tabpanel"
              aria-labelledby="pulse-studio-tab-btn-personality"
              data-testid="pulse-studio-panel-personality"
              className="pulse-studio__body-inner"
            >
              <section className="pulse-studio__section">
                <div className="pulse-studio__section-head">
                  <h3 className="pulse-studio__section-title">{t('pulse.studio.presetsLabel')}</h3>
                </div>
                <div
                  className="pulse-studio__presets"
                  role="group"
                  aria-label={t('pulse.studio.presetsLabel')}
                >
                  {PULSE_PERSONALITY_PRESETS.map((preset) => {
                    const active = traitsMatchPreset(draftTraits, preset)
                    return (
                      <button
                        key={preset.id}
                        type="button"
                        data-testid={`pulse-preset-${preset.id}`}
                        aria-pressed={active}
                        className={`pulse-studio__preset-btn${active ? ' is-active' : ''}`}
                        onClick={() => handleApplyPersonalityPreset(preset)}
                      >
                        {t(preset.labelKey)}
                      </button>
                    )
                  })}
                </div>
              </section>

              <section className="pulse-studio__section">
                <div className="pulse-studio__section-head">
                  <h3 className="pulse-studio__section-title">{t('pulse.studio.traitsLabel')}</h3>
                </div>
                <div className="pulse-studio__traits">
                  {TRAIT_ORDER.map((key) => {
                    const bound = PULSE_TRAIT_BOUNDS[key]
                    const copy = TRAIT_COPY[key]
                    const value = draftTraits[key]
                    return (
                      <div key={key} className="pulse-studio__trait-row">
                        <div className="pulse-studio__trait-head">
                          <label htmlFor={`pulse-trait-${key}`} className="pulse-studio__label">
                            {t(copy.nameKey)}
                          </label>
                          <span className="pulse-studio__trait-value">
                            {`${Math.round(value * 100)}%`}
                          </span>
                        </div>
                        <p className="pulse-studio__hint">{t(copy.descKey)}</p>
                        <input
                          id={`pulse-trait-${key}`}
                          type="range"
                          className="pulse-studio__slider"
                          data-testid={`pulse-trait-slider-${key}`}
                          min={bound.min}
                          max={bound.max}
                          step={0.01}
                          value={value}
                          onChange={(event) => handleTraitChange(key, event.target.value)}
                        />
                        {key === 'candor' && (
                          <p
                            className="pulse-studio__candor-note"
                            data-testid="pulse-candor-floor-note"
                          >
                            {t('pulse.studio.candorFloorNote')}
                          </p>
                        )}
                      </div>
                    )
                  })}
                </div>
              </section>

              <section className="pulse-studio__section">
                <div className="pulse-studio__section-head">
                  <h3 className="pulse-studio__section-title">
                    {t('pulse.studio.styleNotesLabel')}
                  </h3>
                </div>
                <div className="pulse-studio__note-composer">
                  <input
                    type="text"
                    className="pulse-studio__input"
                    data-testid="pulse-style-note-input"
                    aria-label={t('pulse.studio.styleNotesLabel')}
                    placeholder={t('pulse.studio.styleNotesPlaceholder')}
                    value={newNoteText}
                    onChange={(event) => setNewNoteText(event.target.value)}
                    onKeyDown={handleStyleNoteKeyDown}
                  />
                  <button
                    type="button"
                    className="orin-glass-button"
                    data-testid="pulse-style-note-add"
                    onClick={handleAddStyleNote}
                  >
                    {t('pulse.studio.addNote')}
                  </button>
                </div>

                {draftStyleNotes.length > 0 && (
                  <ul className="pulse-studio__notes-list" data-testid="pulse-style-notes-list">
                    {draftStyleNotes.map((note, idx) => (
                      <li key={`${idx}-${note}`} className="pulse-studio__note-item">
                        <span className="pulse-studio__note-text">{note}</span>
                        <button
                          type="button"
                          className="orin-glass-button pulse-studio__small-btn"
                          data-testid={`pulse-style-note-remove-${idx}`}
                          aria-label={t('pulse.studio.removeNote')}
                          onClick={() => handleRemoveStyleNote(idx)}
                        >
                          {t('common.actions.remove')}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              <section className="pulse-studio__section">
                <div className="pulse-studio__section-head">
                  <h3 className="pulse-studio__section-title">{t('pulse.studio.rhythmTitle')}</h3>
                  <p className="pulse-studio__section-desc">{t('pulse.autonomy.description')}</p>
                </div>

                <div className="pulse-studio__field">
                  <span className="pulse-studio__label">{t('pulse.autonomy.label')}</span>
                  <div
                    className="pulse-studio__autonomy-grid"
                    role="group"
                    aria-label={t('pulse.autonomy.label')}
                  >
                    {AUTONOMY_LEVELS.map((item) => {
                      const active = draftAutonomy === item.level
                      return (
                        <button
                          key={item.level}
                          type="button"
                          data-testid={`pulse-studio-autonomy-${item.level}`}
                          aria-pressed={active}
                          className={`pulse-studio__choice-card${active ? ' is-active' : ''}`}
                          onClick={() => {
                            setDraftAutonomy(item.level)
                            setSaveFeedback({ kind: 'idle' })
                          }}
                        >
                          <span className="pulse-studio__choice-title">{t(item.nameKey)}</span>
                          <span className="pulse-studio__choice-desc">
                            {t(item.descriptionKey)}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                </div>

                <div className="pulse-studio__field">
                  <label className="pulse-studio__label" htmlFor="pulse-studio-session-mode">
                    {t('pulse.sessionMode.label')}
                  </label>
                  <p className="pulse-studio__hint">{t('pulse.sessionMode.description')}</p>
                  <select
                    id="pulse-studio-session-mode"
                    className="pulse-studio__select"
                    data-testid="pulse-studio-session-mode"
                    value={
                      (draftSessionMode === undefined ? pulse.session_permission_mode : draftSessionMode) ?? ''
                    }
                    onChange={(event) => {
                      setDraftSessionMode(parseSessionPermissionMode(event.target.value))
                      setSaveFeedback({ kind: 'idle' })
                    }}
                  >
                    <option value="">{t('pulse.sessionMode.automatic')}</option>
                    {PULSE_SESSION_PERMISSION_MODES.map((mode) => (
                      <option key={mode} value={mode}>
                        {t(`pulse.sessionMode.${mode}` as TranslationKey)}
                      </option>
                    ))}
                  </select>
                </div>

                <div className="pulse-studio__field">
                  <span className="pulse-studio__label">{t('settings.pulse.activityPaceLabel')}</span>
                  <p className="pulse-studio__hint">
                    {t('settings.pulse.activityPaceDescription')}
                  </p>
                  <div
                    className="pulse-studio__segmented"
                    role="group"
                    aria-label={t('settings.pulse.activityPaceLabel')}
                  >
                    {ACTIVITY_PACES.map((pace) => {
                      const active = activePace === pace.id
                      return (
                        <button
                          key={pace.id}
                          type="button"
                          data-testid={`pulse-studio-pace-${pace.id}`}
                          aria-pressed={active}
                          className={`pulse-studio__segmented-btn${active ? ' is-active' : ''}`}
                          onClick={() => {
                            setDraftDailyBudget(pace.budget)
                            setSaveFeedback({ kind: 'idle' })
                          }}
                        >
                          {t(pace.labelKey)}
                        </button>
                      )
                    })}
                  </div>

                  {isDeveloper && (
                    <div className="pulse-studio__field">
                      <label htmlFor="pulse-studio-daily-budget" className="pulse-studio__hint">
                        {t('pulse.workspace.dailyBudgetSummary', {
                          used: String(pulse.tokens_used_today),
                          total: String(draftDailyBudget),
                        })}
                      </label>
                      <input
                        id="pulse-studio-daily-budget"
                        type="number"
                        min={10000}
                        step={10000}
                        className="pulse-studio__input"
                        data-testid="pulse-studio-daily-budget-input"
                        value={draftDailyBudget}
                        onChange={(event) => {
                          const parsed = Number.parseInt(event.target.value, 10)
                          if (Number.isFinite(parsed) && parsed > 0) {
                            setDraftDailyBudget(parsed)
                            setSaveFeedback({ kind: 'idle' })
                          }
                        }}
                      />
                    </div>
                  )}
                </div>

                <div className="pulse-studio__field">
                  <button
                    type="button"
                    role="switch"
                    aria-checked={draftQuietEnabled}
                    data-testid="pulse-studio-quiet-hours-toggle"
                    className={`pulse-studio__switch${draftQuietEnabled ? ' is-active' : ''}`}
                    onClick={() => {
                      setDraftQuietEnabled((prev) => !prev)
                      setSaveFeedback({ kind: 'idle' })
                    }}
                  >
                    <div className="pulse-studio__switch-copy">
                      <span className="pulse-studio__label">
                        {t('settings.pulseVoice.quietHoursTitle')}
                      </span>
                      <span className="pulse-studio__hint">
                        {t('settings.pulseVoice.quietHoursDescription')}
                      </span>
                    </div>
                    <span className="pulse-studio__switch-track" aria-hidden="true">
                      <span className="pulse-studio__switch-thumb" />
                    </span>
                  </button>

                  {draftQuietEnabled && (
                    <div className="pulse-studio__field-grid">
                      <div className="pulse-studio__field">
                        <label htmlFor="pulse-studio-quiet-start" className="pulse-studio__label">
                          {t('settings.pulse.quietHoursStartLabel')}
                        </label>
                        <input
                          id="pulse-studio-quiet-start"
                          type="time"
                          className="pulse-studio__input"
                          data-testid="pulse-studio-quiet-start"
                          value={draftQuietStart}
                          onChange={(event) => {
                            setDraftQuietStart(event.target.value)
                            setSaveFeedback({ kind: 'idle' })
                          }}
                        />
                      </div>
                      <div className="pulse-studio__field">
                        <label htmlFor="pulse-studio-quiet-end" className="pulse-studio__label">
                          {t('settings.pulse.quietHoursEndLabel')}
                        </label>
                        <input
                          id="pulse-studio-quiet-end"
                          type="time"
                          className="pulse-studio__input"
                          data-testid="pulse-studio-quiet-end"
                          value={draftQuietEnd}
                          onChange={(event) => {
                            setDraftQuietEnd(event.target.value)
                            setSaveFeedback({ kind: 'idle' })
                          }}
                        />
                      </div>
                    </div>
                  )}
                </div>
              </section>

              <section className="pulse-studio__discord-card">
                <div className="pulse-studio__section-head">
                  <h3 className="pulse-studio__section-title">
                    {t('pulse.studio.discordShortcutTitle')}
                  </h3>
                  <p className="pulse-studio__section-desc">
                    {t('pulse.studio.discordShortcutDescription')}
                  </p>
                </div>
                <DiscordShortcutLink onNavigate={handleClose} />
              </section>
            </div>
          )}

          {activeTab === 'soul' && (
            <div
              id="pulse-studio-panel-soul"
              role="tabpanel"
              aria-labelledby="pulse-studio-tab-btn-soul"
              data-testid="pulse-studio-panel-soul"
              className="pulse-studio__body-inner"
            >
              <section className="pulse-studio__section">
                <div className="pulse-studio__section-head">
                  <h3 className="pulse-studio__section-title">{t('pulse.studio.soulTitle')}</h3>
                  <p className="pulse-studio__section-desc">{t('pulse.studio.soulDescription')}</p>
                  {soulPath && (
                    <code className="pulse-studio__soul-path" data-testid="pulse-soul-path">
                      {soulPath}
                    </code>
                  )}
                </div>

                <div className="pulse-studio__field">
                  <label htmlFor="pulse-soul-editor" className="pulse-studio__label">
                    {t('pulse.studio.soulEditorLabel')}
                  </label>
                  <textarea
                    id="pulse-soul-editor"
                    className="pulse-studio__textarea pulse-studio__textarea--mono"
                    data-testid="pulse-soul-editor"
                    value={soulContent}
                    disabled={isSoulLoading}
                    onChange={(event) => {
                      setSoulContent(event.target.value)
                      setSoulFeedback({ kind: 'idle' })
                    }}
                  />
                </div>

                <div className="pulse-studio__action-row">
                  <button
                    type="button"
                    className="orin-glass-button orin-glass-button--primary"
                    data-testid="pulse-soul-save-button"
                    disabled={soulSaving || isSoulLoading}
                    onClick={() => void handleSaveSoul()}
                  >
                    {soulSaving ? t('pulse.studio.savingSoul') : t('pulse.studio.saveSoul')}
                  </button>
                  <button
                    type="button"
                    className="orin-glass-button"
                    data-testid="pulse-soul-sync-button"
                    disabled={soulSyncing || isSoulLoading}
                    onClick={() => void handleSyncSoul()}
                  >
                    {soulSyncing
                      ? t('pulse.studio.syncingFromDisk')
                      : t('pulse.studio.syncFromDisk')}
                  </button>
                </div>

                {soulClamped && (
                  <p
                    className="pulse-studio__notice pulse-studio__notice--warn"
                    role="status"
                    data-testid="pulse-soul-clamped-notice"
                  >
                    {t('pulse.studio.soulClampedNotice')}
                  </p>
                )}

                {soulFeedback.kind === 'saved' && (
                  <p
                    className="pulse-studio__notice pulse-studio__notice--success"
                    role="status"
                    data-testid="pulse-soul-status"
                  >
                    {soulFeedback.message}
                  </p>
                )}

                {soulFeedback.kind === 'error' && (
                  <p
                    className="pulse-studio__notice pulse-studio__notice--error"
                    role="alert"
                    data-testid="pulse-soul-error"
                  >
                    {soulFeedback.message}
                  </p>
                )}
              </section>

              <section className="pulse-studio__section">
                <div className="pulse-studio__section-head">
                  <h3 className="pulse-studio__section-title">
                    {t('pulse.studio.memoriesTitle')}
                  </h3>
                </div>

                {memoryError && (
                  <p className="pulse-studio__notice pulse-studio__notice--error" role="alert">
                    {memoryError}
                  </p>
                )}

                {isSoulLoading ? (
                  <p className="pulse-studio__hint">{t('common.status.loading')}</p>
                ) : memories.length === 0 ? (
                  <p className="pulse-studio__hint" data-testid="pulse-memories-empty">
                    {t('pulse.studio.memoriesEmpty')}
                  </p>
                ) : (
                  <ul className="pulse-studio__memories-list" data-testid="pulse-memories-list">
                    {memories.map((memory) => (
                      <li
                        key={memory.memory_id}
                        className="pulse-studio__memory-item"
                        data-testid={`pulse-memory-item-${memory.memory_id}`}
                      >
                        <span className="pulse-studio__memory-copy">
                          {memory.fact || memory.content}
                        </span>
                        <button
                          type="button"
                          className="orin-glass-button pulse-studio__small-btn"
                          data-testid={`pulse-memory-delete-${memory.memory_id}`}
                          disabled={deletingMemoryId === memory.memory_id}
                          onClick={() => void handleForgetMemory(memory.memory_id)}
                        >
                          {t('pulse.studio.forgetMemory')}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </section>

              {isDeveloper && (
                <details
                  className="pulse-studio__audit-details"
                  data-testid="pulse-studio-audit-log"
                >
                  <summary className="pulse-studio__audit-summary">
                    {t('pulse.studio.auditTitle')}
                  </summary>
                  <div className="pulse-studio__audit-body">
                    {auditEvents.length === 0 ? (
                      <p className="pulse-studio__hint" data-testid="pulse-audit-empty">
                        {t('pulse.studio.auditEmpty')}
                      </p>
                    ) : (
                      <ul className="pulse-studio__audit-list">
                        {auditEvents.map((event) => {
                          const reason =
                            typeof event.payload.reason === 'string' && event.payload.reason
                              ? event.payload.reason
                              : event.event_type
                          return (
                            <li
                              key={event.id}
                              className="pulse-studio__audit-item"
                              data-testid={`pulse-audit-event-${event.id}`}
                            >
                              <span>{reason}</span>
                              {event.created_at && (
                                <span className="pulse-studio__audit-time">{event.created_at}</span>
                              )}
                            </li>
                          )
                        })}
                      </ul>
                    )}
                  </div>
                </details>
              )}
            </div>
          )}

          {activeTab === 'objectives' && (
            <div
              id="pulse-studio-panel-objectives"
              role="tabpanel"
              aria-labelledby="pulse-studio-tab-btn-objectives"
              data-testid="pulse-studio-panel-objectives"
              className="pulse-studio__body-inner"
            >
              {isObjectivesLoading ? (
                <p className="pulse-studio__hint" role="status">
                  {t('common.status.loading')}
                </p>
              ) : (
                <PulseObjectivesPanel
                  key={pulse.pulse_id}
                  client={client}
                  pulseId={pulse.pulse_id}
                  objectives={objectives}
                  onObjectivesChange={setObjectives}
                  className="pulse-studio__objectives-panel"
                />
              )}
            </div>
          )}
        </div>

        <div className="pulse-studio__manage-strip">
          <PulseManageHistoryLink
            pulseId={pulse.pulse_id}
            isPrimary={pulse.is_primary}
            onNavigate={handleClose}
          />
        </div>

        {activeTab !== 'soul' && activeTab !== 'objectives' && (
          <footer className="pulse-studio__footer">
            <div className="pulse-studio__status-slot">
              {saveFeedback.kind === 'saved' && (
                <span
                  className="pulse-studio__status pulse-studio__status--saved"
                  role="status"
                  data-testid="pulse-studio-save-status"
                >
                  {saveFeedback.message}
                </span>
              )}
              {saveFeedback.kind === 'error' && (
                <span
                  className="pulse-studio__status pulse-studio__status--error"
                  role="alert"
                  data-testid="pulse-studio-save-error"
                >
                  {saveFeedback.message}
                </span>
              )}
            </div>
            <button
              type="button"
              className="orin-glass-button orin-glass-button--primary"
              data-testid="pulse-studio-save-button"
              disabled={isSaving}
              onClick={() => void handleSaveChanges()}
            >
              {isSaving ? t('pulse.studio.saving') : t('pulse.studio.saveChanges')}
            </button>
          </footer>
        )}
      </motion.aside>
      <CreatePulseModal
        isOpen={createModalOpen}
        client={client}
        onClose={() => setCreateModalOpen(false)}
        onCreated={handlePulseCreated}
      />
    </div>
  )
}

export function PulseStudioDrawer({
  isOpen,
  client,
  pulse,
  initialTab = 'identity',
  onClose,
  onPulseUpdated,
  onPulseDeleted,
  onSelectPulse,
  onStartVoice,
}: PulseStudioDrawerProps) {
  if (!isOpen || !pulse) {
    return null
  }

  return (
    <PulseStudioSheet
      key={`${pulse.pulse_id}:${initialTab}`}
      client={client}
      pulse={pulse}
      initialTab={initialTab}
      onClose={onClose}
      onPulseUpdated={onPulseUpdated}
      onPulseDeleted={onPulseDeleted}
      onSelectPulse={onSelectPulse}
      onStartVoice={onStartVoice}
    />
  )
}
