import { motion } from 'motion/react'
import { useCallback, useEffect, useId, useMemo, useRef, useState, type JSX } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import { saveUserPreferences, type ExperienceMode } from '../../api/auth'
import { createBrowserApiClient, type ApiClient } from '../../api/client'
import { updateFriendPersona } from '../../api/conversations'
import { ApiError } from '../../api/errors'
import {
  configureProvider,
  getAntigravityCliStatus,
  getClaudeCliStatus,
  getCodexCliStatus,
  getOnboardingStatus,
  testOllamaConnection,
  type OnboardingStatus,
  type ProviderName,
} from '../../api/providers'
import { createPulseObjective, listPulses, updatePulse } from '../../api/pulses'
import { useTheme } from '../../app/ThemeContext'
import { useUserPreferences } from '../../app/UserPreferencesContext'
import { Brand } from '../../components/Brand'
import { useProtectedSurface } from '../../components/ProtectedSurface'
import {
  DEFAULT_MASCOT_PRESET,
  DEFAULT_ORB_PRESET,
  DEFAULT_PLUSH_PRESET,
  PULSE_MASCOT_PRESETS,
  PULSE_ORB_PRESETS,
  PULSE_PLUSH_PRESETS,
  PulseAvatar,
  isMascotPreset,
  isOrbPreset,
  isPlushPreset,
  type MascotPreset,
  type OrbPreset,
  type PlushPreset,
  type PulseAvatarFamily,
  type PulseAvatarPreset,
} from '../../components/PulseAvatar'
import {
  LANGUAGE_PRESETS,
  detectBrowserPreferredLanguage,
  sanitizePreferredLanguage,
  useI18n,
  type TranslationKey,
  type UiLocale,
} from '../../i18n'
import { ORIN_FADE_BLUR, motionTransition } from '../../styles/motion'
import { afterOnboarding } from './destination'
import './onboarding.css'

export type OnboardingStepId = 1 | 2 | 3

export const ONBOARDING_DISPLAY_NAME_KEY = 'orin.user.displayName'
export const ONBOARDING_COMPLETED_KEY = 'orin.onboarding.completed'
export const ONBOARDING_FRIEND_NAME_KEY = 'orin.friend.name'
export const ONBOARDING_FRIEND_TONE_KEY = 'orin.friend.tone'

type CloudProviderId = 'openrouter' | 'openai' | 'anthropic' | 'nvidia'
type AdvancedProviderId = 'ollama' | 'omniroute' | 'opencode'
type CliProviderId = 'claude-cli' | 'openai-codex' | 'google-antigravity'
type GoalId = 'organize' | 'research' | 'business' | 'create' | 'code'

const CUSTOM_LANGUAGE_SENTINEL = '__custom__'
const VOICE_PREVIEW_DURATION_MS = 1800

const CLOUD_PROVIDERS: ReadonlyArray<{
  value: CloudProviderId
  label: string
  descriptionKey: TranslationKey
  keyUrl: string
}> = [
  {
    value: 'openrouter',
    label: 'OpenRouter',
    descriptionKey: 'onboarding.step2.providers.openrouter',
    keyUrl: 'https://openrouter.ai/keys',
  },
  {
    value: 'openai',
    label: 'OpenAI',
    descriptionKey: 'onboarding.step2.providers.openai',
    keyUrl: 'https://platform.openai.com/api-keys',
  },
  {
    value: 'anthropic',
    label: 'Anthropic',
    descriptionKey: 'onboarding.step2.providers.anthropic',
    keyUrl: 'https://console.anthropic.com/settings/keys',
  },
  {
    value: 'nvidia',
    label: 'NVIDIA',
    descriptionKey: 'onboarding.step2.providers.nvidia',
    keyUrl: 'https://build.nvidia.com/settings/api-keys',
  },
]

const ADVANCED_PROVIDERS: ReadonlyArray<{
  value: AdvancedProviderId
  label: string
  descriptionKey: TranslationKey
  defaultUrl: string
  requiresKey: boolean
}> = [
  {
    value: 'ollama',
    label: 'Ollama',
    descriptionKey: 'onboarding.step2.providers.ollama',
    defaultUrl: 'http://localhost:11434',
    requiresKey: false,
  },
  {
    value: 'omniroute',
    label: 'OmniRoute',
    descriptionKey: 'onboarding.step2.providers.omniroute',
    defaultUrl: 'http://127.0.0.1:20128/v1',
    requiresKey: false,
  },
  {
    value: 'opencode',
    label: 'OpenCode',
    descriptionKey: 'onboarding.step2.providers.opencode',
    defaultUrl: 'http://127.0.0.1:4096',
    requiresKey: false,
  },
]

const CLI_PROVIDERS: ReadonlyArray<{
  id: CliProviderId
  label: string
}> = [
  { id: 'claude-cli', label: 'Claude CLI' },
  { id: 'openai-codex', label: 'OpenAI Codex CLI' },
  { id: 'google-antigravity', label: 'Antigravity CLI' },
]

const GOAL_CHIPS: ReadonlyArray<{
  id: GoalId
  labelKey: TranslationKey
}> = [
  { id: 'organize', labelKey: 'onboarding.step3.goals.organizeDay' },
  { id: 'research', labelKey: 'onboarding.step3.goals.researchLearn' },
  { id: 'business', labelKey: 'onboarding.step3.goals.manageProjects' },
  { id: 'create', labelKey: 'onboarding.step3.goals.writeCreate' },
  { id: 'code', labelKey: 'onboarding.step3.goals.buildSoftware' },
]

const PLUSH_NAME_KEYS: Record<PlushPreset, TranslationKey> = {
  cloud: 'pulse.plush.cloud.name',
  star: 'pulse.plush.star.name',
  drop: 'pulse.plush.drop.name',
  heart: 'pulse.plush.heart.name',
  frog: 'pulse.plush.frog.name',
  pebble: 'pulse.plush.pebble.name',
  flame: 'pulse.plush.flame.name',
  bunny: 'pulse.plush.bunny.name',
}

const PLUSH_DESC_KEYS: Record<PlushPreset, TranslationKey> = {
  cloud: 'pulse.plush.cloud.description',
  star: 'pulse.plush.star.description',
  drop: 'pulse.plush.drop.description',
  heart: 'pulse.plush.heart.description',
  frog: 'pulse.plush.frog.description',
  pebble: 'pulse.plush.pebble.description',
  flame: 'pulse.plush.flame.description',
  bunny: 'pulse.plush.bunny.description',
}

const ORB_NAME_KEYS: Record<OrbPreset, TranslationKey> = {
  aura: 'pulse.orbs.aura.name',
  prism: 'pulse.orbs.prism.name',
  solar: 'pulse.orbs.solar.name',
  nebula: 'pulse.orbs.nebula.name',
  monolith: 'pulse.orbs.monolith.name',
}

const ORB_DESC_KEYS: Record<OrbPreset, TranslationKey> = {
  aura: 'pulse.orbs.aura.description',
  prism: 'pulse.orbs.prism.description',
  solar: 'pulse.orbs.solar.description',
  nebula: 'pulse.orbs.nebula.description',
  monolith: 'pulse.orbs.monolith.description',
}

const MASCOT_NAME_KEYS: Record<MascotPreset, TranslationKey> = {
  orin_glass: 'pulse.mascots.orin_glass.name',
  orin_soft_3d: 'pulse.mascots.orin_soft_3d.name',
  spark_spirit: 'pulse.mascots.spark_spirit.name',
  pixel_companion: 'pulse.mascots.pixel_companion.name',
}

const MASCOT_DESC_KEYS: Record<MascotPreset, TranslationKey> = {
  orin_glass: 'pulse.mascots.orin_glass.description',
  orin_soft_3d: 'pulse.mascots.orin_soft_3d.description',
  spark_spirit: 'pulse.mascots.spark_spirit.description',
  pixel_companion: 'pulse.mascots.pixel_companion.description',
}

const STEP_TITLE_KEYS: Record<OnboardingStepId, TranslationKey> = {
  1: 'onboarding.step1.title',
  2: 'onboarding.step2.title',
  3: 'onboarding.step3.title',
}

type CliStatusSnapshot = {
  installed: boolean
  authenticated: boolean
}

export function sanitizeOnboardingDisplayName(rawName?: string | null): string {
  if (typeof rawName !== 'string') return ''
  const cleaned = Array.from(rawName)
    .filter((ch) => {
      const code = ch.charCodeAt(0)
      return code > 0x1f && code !== 0x7f
    })
    .join('')
    .trim()
  if (!cleaned) return ''
  return cleaned.slice(0, 60)
}

function readStoredString(key: string, fallback: string): string {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return fallback
    const raw = window.localStorage.getItem(key)
    return raw && raw.trim() ? raw.trim() : fallback
  } catch {
    return fallback
  }
}

function writeStoredString(key: string, value: string): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(key, value)
    }
  } catch {
    // Ignore storage errors in restricted environments
  }
}

function parseStepParam(raw: string | null, fallback: OnboardingStepId): OnboardingStepId {
  if (raw === '1') return 1
  if (raw === '2') return 2
  if (raw === '3' || raw === '4') return 3
  return fallback
}

function isKnownLanguagePreset(code: string): boolean {
  return LANGUAGE_PRESETS.some((preset) => preset.code === code)
}

function resolveInitialPreferredLanguage(contextLang: string): {
  selectValue: string
  customValue: string
} {
  const stored = readStoredString('orin.user.preferredLanguage', '')
  const candidate = stored || (contextLang && contextLang !== 'auto' ? contextLang : detectBrowserPreferredLanguage())
  const sanitized = sanitizePreferredLanguage(candidate)
  if (isKnownLanguagePreset(sanitized)) {
    return { selectValue: sanitized, customValue: '' }
  }
  return { selectValue: CUSTOM_LANGUAGE_SENTINEL, customValue: sanitized }
}

export type OnboardingWizardProps = {
  client?: ApiClient
  initialStep?: OnboardingStepId
}

export function OnboardingWizard({
  client,
  initialStep,
}: OnboardingWizardProps): JSX.Element {
  const apiClient = useMemo(() => client ?? createBrowserApiClient(), [client])
  const navigate = useNavigate()
  const [searchParams] = useSearchParams()
  const { locale, setLocale, t } = useI18n()
  const { reduceMotion } = useTheme()
  const userPrefs = useUserPreferences()
  const protectedSecret = useProtectedSurface()

  const displayNameInputId = useId()
  const responseLanguageSelectId = useId()
  const customLanguageInputId = useId()
  const apiKeyInputId = useId()
  const advancedUrlInputId = useId()
  const advancedKeyInputId = useId()
  const pulseNameInputId = useId()
  const customGoalInputId = useId()

  const resolvedInitialStep = initialStep ?? parseStepParam(searchParams.get('step'), 1)
  const [currentStep, setCurrentStep] = useState<OnboardingStepId>(resolvedInitialStep)

  const headingRef = useRef<HTMLHeadingElement | null>(null)
  const isFirstStepRenderRef = useRef(true)
  useEffect(() => {
    if (isFirstStepRenderRef.current) {
      isFirstStepRenderRef.current = false
      return
    }
    headingRef.current?.focus()
  }, [currentStep])

  // Step 1 state
  const [displayName, setDisplayName] = useState<string>(() =>
    readStoredString(ONBOARDING_DISPLAY_NAME_KEY, userPrefs.displayName || ''),
  )
  const initialLang = useMemo(
    () => resolveInitialPreferredLanguage(userPrefs.preferredLanguage),
    // Initialize once on mount so user edits are never clobbered
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )
  const [languageSelect, setLanguageSelect] = useState<string>(initialLang.selectValue)
  const [customLanguage, setCustomLanguage] = useState<string>(initialLang.customValue)

  // Step 2 state
  const [statusChecked, setStatusChecked] = useState<boolean>(false)
  const [onboardingStatus, setOnboardingStatus] = useState<OnboardingStatus | null>(null)
  const [cliStatuses, setCliStatuses] = useState<Record<CliProviderId, CliStatusSnapshot | null>>({
    'claude-cli': null,
    'openai-codex': null,
    'google-antigravity': null,
  })
  const [showManualConnection, setShowManualConnection] = useState<boolean>(false)
  const [selectedProvider, setSelectedProvider] = useState<CloudProviderId>('openrouter')
  const [apiKey, setApiKey] = useState<string>('')
  const [showKey, setShowKey] = useState<boolean>(false)
  const [selectedCli, setSelectedCli] = useState<CliProviderId | null>(null)
  const [advancedOpen, setAdvancedOpen] = useState<boolean>(false)
  const [advancedProvider, setAdvancedProvider] = useState<AdvancedProviderId>('ollama')
  const [advancedBaseUrl, setAdvancedBaseUrl] = useState<string>('http://localhost:11434')
  const [advancedApiKey, setAdvancedApiKey] = useState<string>('')
  const [testingConnection, setTestingConnection] = useState<boolean>(false)
  const [connectionVerified, setConnectionVerified] = useState<boolean>(false)
  const [errorMessage, setErrorMessage] = useState<string | null>(null)

  // Step 3 state (default to 3D plush `plum` for new Pulses)
  const [mascotFamily, setMascotFamily] = useState<PulseAvatarFamily>('plush')
  const [mascotPreset, setMascotPreset] = useState<PulseAvatarPreset>(DEFAULT_PLUSH_PRESET)
  const [classicFamilyTab, setClassicFamilyTab] = useState<'orb' | 'mascot'>('orb')
  const [lastPlushPreset, setLastPlushPreset] = useState<PlushPreset>(DEFAULT_PLUSH_PRESET)
  const [lastOrbPreset, setLastOrbPreset] = useState<OrbPreset>(DEFAULT_ORB_PRESET)
  const [lastMascotPreset, setLastMascotPreset] = useState<MascotPreset>(DEFAULT_MASCOT_PRESET)
  const [hoveredAvatarTile, setHoveredAvatarTile] = useState<string | null>(null)
  const [pulseName, setPulseName] = useState<string>(() =>
    readStoredString(ONBOARDING_FRIEND_NAME_KEY, 'Pulse'),
  )
  const [selectedGoals, setSelectedGoals] = useState<GoalId[]>([])
  const [customGoal, setCustomGoal] = useState<string>('')
  const [previewingVoice, setPreviewingVoice] = useState<boolean>(false)
  const [finishing, setFinishing] = useState<boolean>(false)
  const voicePreviewTimerRef = useRef<number | null>(null)

  const clearVoicePreview = useCallback(() => {
    if (voicePreviewTimerRef.current !== null && typeof window !== 'undefined') {
      window.clearTimeout(voicePreviewTimerRef.current)
      voicePreviewTimerRef.current = null
    }
    try {
      if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
        window.speechSynthesis?.cancel()
      }
    } catch {
      // Ignore speech synthesis errors on unsupported platforms
    }
    setPreviewingVoice(false)
  }, [])

  useEffect(() => {
    return () => {
      if (voicePreviewTimerRef.current !== null && typeof window !== 'undefined') {
        window.clearTimeout(voicePreviewTimerRef.current)
        voicePreviewTimerRef.current = null
      }
      try {
        if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
          window.speechSynthesis?.cancel()
        }
      } catch {
        // Ignore cleanup errors
      }
    }
  }, [])

  // Probe onboarding status + local CLIs when entering Step 2
  useEffect(() => {
    if (currentStep !== 2) return
    let active = true
    const controller = new AbortController()

    void Promise.allSettled([
      getOnboardingStatus(apiClient, controller.signal),
      getClaudeCliStatus(apiClient, controller.signal),
      getCodexCliStatus(apiClient, controller.signal),
      getAntigravityCliStatus(apiClient, controller.signal),
    ])
      .then(([statusRes, claudeRes, codexRes, agyRes]) => {
        if (!active) return
        if (statusRes.status === 'fulfilled') {
          setOnboardingStatus(statusRes.value)
        }
        setCliStatuses({
          'claude-cli':
            claudeRes.status === 'fulfilled'
              ? {
                  installed: claudeRes.value.installed,
                  authenticated: claudeRes.value.authenticated,
                }
              : { installed: false, authenticated: false },
          'openai-codex':
            codexRes.status === 'fulfilled'
              ? {
                  installed: codexRes.value.installed,
                  authenticated: codexRes.value.authenticated,
                }
              : { installed: false, authenticated: false },
          'google-antigravity':
            agyRes.status === 'fulfilled'
              ? {
                  installed: agyRes.value.installed,
                  authenticated: agyRes.value.authenticated,
                }
              : { installed: false, authenticated: false },
        })
      })
      .finally(() => {
        if (active) setStatusChecked(true)
      })

    return () => {
      active = false
      controller.abort()
    }
  }, [apiClient, currentStep])

  const statusLoading = currentStep === 2 && !statusChecked

  const effectivePreferredLanguage = useMemo(() => {
    if (languageSelect === CUSTOM_LANGUAGE_SENTINEL) {
      return sanitizePreferredLanguage(customLanguage)
    }
    return sanitizePreferredLanguage(languageSelect)
  }, [languageSelect, customLanguage])

  const authenticatedClis = useMemo(() => {
    const statusAvailable = new Set(onboardingStatus?.available_clis ?? [])
    return CLI_PROVIDERS.filter((cli) => {
      const probed = cliStatuses[cli.id]
      return probed?.authenticated === true || statusAvailable.has(cli.id)
    })
  }, [cliStatuses, onboardingStatus])

  const sharedPoolReady = onboardingStatus?.shared_pool_available === true
  const personalProvidersReady = (onboardingStatus?.configured_providers.length ?? 0) > 0
  const cliReady = authenticatedClis.length > 0
  const isAutoReady = sharedPoolReady || personalProvidersReady || cliReady

  const selectedCloudMeta = useMemo(
    () => CLOUD_PROVIDERS.find((p) => p.value === selectedProvider) ?? CLOUD_PROVIDERS[0],
    [selectedProvider],
  )

  const selectedAdvancedMeta = useMemo(
    () => ADVANCED_PROVIDERS.find((p) => p.value === advancedProvider) ?? ADVANCED_PROVIDERS[0],
    [advancedProvider],
  )

  function handleLocaleChange(nextLocale: UiLocale) {
    setLocale(nextLocale, { persist: true })
  }

  function persistStepOneLocal() {
    const safeName = sanitizeOnboardingDisplayName(displayName)
    setDisplayName(safeName)
    if (safeName) {
      writeStoredString(ONBOARDING_DISPLAY_NAME_KEY, safeName)
    }
  }

  function goToStep(step: OnboardingStepId) {
    if (currentStep === 1) {
      persistStepOneLocal()
    }
    if (currentStep === 3 && step !== 3) {
      clearVoicePreview()
    }
    setErrorMessage(null)
    setCurrentStep(step)
  }

  function handleBack() {
    if (currentStep === 2) goToStep(1)
    else if (currentStep === 3) goToStep(2)
  }

  function handleNext() {
    if (currentStep === 1) goToStep(2)
    else if (currentStep === 2) goToStep(3)
  }

  async function handleConnectCloudProvider() {
    const trimmedKey = apiKey.trim()
    if (!trimmedKey) {
      setConnectionVerified(false)
      setErrorMessage(t('onboarding.errors.emptyApiKey'))
      return
    }

    setTestingConnection(true)
    setErrorMessage(null)
    setConnectionVerified(false)

    try {
      await configureProvider(apiClient, selectedProvider as ProviderName, {
        apiKey: trimmedKey,
        enabled: true,
      })
      setConnectionVerified(true)
    } catch (error) {
      setConnectionVerified(false)
      if (error instanceof ApiError && (error.status === 401 || error.status === 403)) {
        setErrorMessage(t('onboarding.errors.invalidApiKey'))
      } else if (error instanceof ApiError && error.status === 0) {
        setErrorMessage(t('onboarding.errors.providerUnreachable'))
      } else {
        setErrorMessage(t('onboarding.errors.connectionFailed'))
      }
    } finally {
      setTestingConnection(false)
    }
  }

  function handleSelectAdvancedProvider(next: AdvancedProviderId) {
    setAdvancedProvider(next)
    const meta = ADVANCED_PROVIDERS.find((item) => item.value === next)
    if (meta) {
      setAdvancedBaseUrl(meta.defaultUrl)
    }
    setErrorMessage(null)
    setConnectionVerified(false)
  }

  async function handleTestAdvancedProvider() {
    const trimmedUrl = advancedBaseUrl.trim()
    if (!trimmedUrl || !/^https?:\/\//i.test(trimmedUrl)) {
      setConnectionVerified(false)
      setErrorMessage(t('onboarding.errors.providerUnreachable'))
      return
    }

    setTestingConnection(true)
    setErrorMessage(null)
    setConnectionVerified(false)

    try {
      const trimmedKey = advancedApiKey.trim()
      if (advancedProvider === 'ollama') {
        await testOllamaConnection(apiClient, {
          apiKey: trimmedKey,
          baseUrl: trimmedUrl,
        })
        await configureProvider(apiClient, 'ollama', {
          apiKey: trimmedKey,
          baseUrl: trimmedUrl,
          enabled: true,
        })
      } else {
        await configureProvider(apiClient, advancedProvider as ProviderName, {
          apiKey: trimmedKey,
          baseUrl: trimmedUrl,
          enabled: true,
        })
      }
      setConnectionVerified(true)
    } catch {
      setConnectionVerified(false)
      setErrorMessage(t('onboarding.errors.providerUnreachable'))
    } finally {
      setTestingConnection(false)
    }
  }

  function handleSelectFamily(family: PulseAvatarFamily) {
    setMascotFamily(family)
    if (family === 'plush') {
      setMascotPreset(isPlushPreset(lastPlushPreset) ? lastPlushPreset : DEFAULT_PLUSH_PRESET)
    } else if (family === 'orb') {
      setClassicFamilyTab('orb')
      setMascotPreset(isOrbPreset(lastOrbPreset) ? lastOrbPreset : DEFAULT_ORB_PRESET)
    } else {
      setClassicFamilyTab('mascot')
      setMascotPreset(isMascotPreset(lastMascotPreset) ? lastMascotPreset : DEFAULT_MASCOT_PRESET)
    }
  }

  function handleSelectAvatarPreset(family: PulseAvatarFamily, preset: PulseAvatarPreset) {
    setMascotFamily(family)
    setMascotPreset(preset)
    if (family === 'plush' && isPlushPreset(preset)) {
      setLastPlushPreset(preset)
    } else if (family === 'orb' && isOrbPreset(preset)) {
      setClassicFamilyTab('orb')
      setLastOrbPreset(preset)
    } else if (family === 'mascot' && isMascotPreset(preset)) {
      setClassicFamilyTab('mascot')
      setLastMascotPreset(preset)
    }
  }

  function handleToggleGoal(goalId: GoalId) {
    const exists = selectedGoals.includes(goalId)
    setSelectedGoals((prev) =>
      prev.includes(goalId) ? prev.filter((item) => item !== goalId) : [...prev, goalId],
    )
    if (!exists && goalId === 'code') {
      userPrefs.markDeveloperSignal()
    }
  }

  function handlePreviewVoice() {
    clearVoicePreview()
    setPreviewingVoice(true)

    if (typeof window !== 'undefined') {
      voicePreviewTimerRef.current = window.setTimeout(() => {
        voicePreviewTimerRef.current = null
        setPreviewingVoice(false)
      }, VOICE_PREVIEW_DURATION_MS)

      try {
        if ('speechSynthesis' in window && typeof window.SpeechSynthesisUtterance === 'function') {
          const utterance = new window.SpeechSynthesisUtterance(t('onboarding.title'))
          utterance.lang = effectivePreferredLanguage === 'auto' ? locale : effectivePreferredLanguage
          utterance.onend = () => {
            if (voicePreviewTimerRef.current !== null) {
              window.clearTimeout(voicePreviewTimerRef.current)
              voicePreviewTimerRef.current = null
            }
            setPreviewingVoice(false)
          }
          utterance.onerror = () => {
            // Keep timed visual fallback active until VOICE_PREVIEW_DURATION_MS completes
          }
          window.speechSynthesis.speak(utterance)
        }
      } catch {
        // Fallback visual speaking state runs cleanly via timeout
      }
    }
  }

  async function handleFinishOnboarding() {
    if (finishing) return
    setFinishing(true)
    clearVoicePreview()

    const safeName = sanitizeOnboardingDisplayName(displayName)
    const safePulseName = sanitizeOnboardingDisplayName(pulseName) || t('pulse.aria.defaultName')
    const wantsDeveloper = selectedGoals.includes('code')
    const experienceMode: ExperienceMode = wantsDeveloper ? 'developer' : 'auto'

    if (wantsDeveloper) {
      userPrefs.markDeveloperSignal()
    }

    const prefPayload = {
      ...(safeName ? { displayName: safeName } : {}),
      uiLocale: locale,
      preferredLanguage: effectivePreferredLanguage,
      experienceMode,
    }

    try {
      await saveUserPreferences(apiClient, prefPayload)
    } catch {
      // Fail-open: never block onboarding completion on backend preference errors
    }

    try {
      await userPrefs.updateUserPreferences(prefPayload, { skipRemote: true })
    } catch {
      // Fail-open context sync
    }

    let primaryPulseId: string | null = null
    try {
      const pulseList = await listPulses(apiClient)
      const primary = pulseList.items.find((item) => item.is_primary) ?? pulseList.items[0] ?? null
      if (!primary) {
        throw new Error('primary_pulse_missing')
      }
      await updatePulse(apiClient, primary.pulse_id, {
        display_name: safePulseName,
        user_nickname: safeName || null,
        mascot_family: mascotFamily,
        mascot_preset: mascotPreset,
        response_language: effectivePreferredLanguage === 'auto' ? null : effectivePreferredLanguage,
      })
      primaryPulseId = primary.pulse_id
    } catch {
      try {
        await updateFriendPersona(apiClient, {
          display_name: safePulseName,
          ...(safeName ? { user_nickname: safeName } : {}),
        })
      } catch {
        // Tolerant fallback: never trap the user on the final onboarding step
      }
    }

    const objectiveTitles: string[] = selectedGoals.map((goalId) => {
      const chip = GOAL_CHIPS.find((item) => item.id === goalId)
      return chip ? t(chip.labelKey) : ''
    }).filter((title) => title.length > 0)

    const trimmedCustomGoal = customGoal.trim()
    if (trimmedCustomGoal) {
      objectiveTitles.push(trimmedCustomGoal)
    }

    if (primaryPulseId && objectiveTitles.length > 0) {
      for (const title of objectiveTitles) {
        try {
          await createPulseObjective(apiClient, {
            pulse_id: primaryPulseId,
            title,
            priority: 'high',
          })
        } catch {
          // Fail-open objective creation
        }
      }
    }

    writeStoredString(ONBOARDING_COMPLETED_KEY, 'true')
    if (safeName) {
      writeStoredString(ONBOARDING_DISPLAY_NAME_KEY, safeName)
    }
    writeStoredString(ONBOARDING_FRIEND_NAME_KEY, safePulseName)
    setFinishing(false)
    navigate(afterOnboarding(searchParams.get('next')))
  }

  const stepTransition = motionTransition(ORIN_FADE_BLUR, reduceMotion)
  const previewPulseName = sanitizeOnboardingDisplayName(pulseName) || t('pulse.aria.defaultName')

  return (
    <div className="onboarding-shell" data-testid="onboarding-wizard">
      <div className="onboarding-shell__ambient orin-ambient-halo" aria-hidden="true" />

      <header className="onboarding-topbar">
        <div className="onboarding-topbar__brand">
          <Brand to="/" ariaLabel={t('common.app.name')} />
        </div>

        <nav
          className="onboarding-progress"
          aria-label={t('onboarding.progressLabel')}
          data-testid="onboarding-stepper"
        >
          <ol className="onboarding-progress__list">
            {([1, 2, 3] as const).map((stepId) => {
              const isActive = currentStep === stepId
              const isCompleted = stepId < currentStep
              return (
                <li
                  key={stepId}
                  className={`onboarding-progress__item${isActive ? ' is-active' : ''}${isCompleted ? ' is-completed' : ''}`}
                >
                  <button
                    type="button"
                    className="onboarding-progress__btn"
                    aria-current={isActive ? 'step' : undefined}
                    onClick={() => goToStep(stepId)}
                    data-testid={`onboarding-step-nav-${stepId}`}
                  >
                    <span className="onboarding-progress__dot" aria-hidden="true">
                      {isCompleted ? (
                        <svg width="12" height="12" viewBox="0 0 12 12" fill="none">
                          <path
                            d="M2.5 6.2L4.9 8.6L9.5 3.6"
                            stroke="currentColor"
                            strokeWidth="1.75"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                        </svg>
                      ) : (
                        stepId
                      )}
                    </span>
                    <span className="onboarding-progress__label">{t(STEP_TITLE_KEYS[stepId])}</span>
                  </button>
                </li>
              )
            })}
          </ol>
        </nav>

        <div
          className="onboarding-locale-pill orin-glass-pill"
          role="group"
          aria-label={t('onboarding.step1.uiLanguageLabel')}
          data-testid="onboarding-locale-toggle"
        >
          <button
            type="button"
            className={`onboarding-locale-pill__btn${locale === 'en' ? ' is-active' : ''}`}
            aria-pressed={locale === 'en'}
            data-testid="onboarding-locale-en"
            onClick={() => handleLocaleChange('en')}
          >
            English
          </button>
          <button
            type="button"
            className={`onboarding-locale-pill__btn${locale === 'pt-BR' ? ' is-active' : ''}`}
            aria-pressed={locale === 'pt-BR'}
            data-testid="onboarding-locale-pt-BR"
            onClick={() => handleLocaleChange('pt-BR')}
          >
            Português
          </button>
        </div>
      </header>

      <main className="onboarding-main" data-testid="onboarding-stage">
        <motion.section
          key={currentStep}
          className="onboarding-sheet orin-glass-sheet"
          initial={reduceMotion ? false : { opacity: 0, y: 10 }}
          animate={{ opacity: 1, y: 0 }}
          transition={stepTransition}
        >
          <div className="onboarding-sheet__eyebrow">
            <span className="onboarding-step-counter">
              {t('onboarding.stepCounter', { current: currentStep, total: 3 })}
            </span>
          </div>

          {currentStep === 1 && (
            <div className="onboarding-step-body" data-testid="onboarding-step-1">
              <div className="onboarding-hero">
                <PulseAvatar family="plush" preset="cloud" state="idle" size={76} />
                <h1 ref={headingRef} tabIndex={-1} className="onboarding-heading">
                  {t('onboarding.step1.title')}
                </h1>
                <p className="onboarding-subtitle">{t('onboarding.step1.subtitle')}</p>
              </div>

              <div className="onboarding-card orin-glass-card">
                <div className="onboarding-field">
                  <label className="onboarding-label" htmlFor={displayNameInputId}>
                    {t('onboarding.step1.nameLabel')}
                  </label>
                  <input
                    id={displayNameInputId}
                    data-testid="onboarding-display-name"
                    type="text"
                    className="onboarding-input"
                    value={displayName}
                    maxLength={60}
                    placeholder={t('onboarding.step1.namePlaceholder')}
                    onChange={(event) => setDisplayName(event.target.value)}
                  />
                  <span className="onboarding-hint">{t('onboarding.step1.nameHint')}</span>
                </div>

                <div className="onboarding-field">
                  <label className="onboarding-label" htmlFor={responseLanguageSelectId}>
                    {t('onboarding.step1.responseLanguageLabel')}
                  </label>
                  <select
                    id={responseLanguageSelectId}
                    data-testid="onboarding-response-language"
                    className="onboarding-select"
                    value={languageSelect}
                    onChange={(event) => setLanguageSelect(event.target.value)}
                  >
                    {LANGUAGE_PRESETS.map((preset) => (
                      <option key={preset.code} value={preset.code}>
                        {preset.code === 'auto'
                          ? t('common.language.autoMatch')
                          : preset.nativeLabel === preset.englishLabel
                            ? preset.nativeLabel
                            : `${preset.nativeLabel} — ${preset.englishLabel}`}
                      </option>
                    ))}
                    <option value={CUSTOM_LANGUAGE_SENTINEL}>{t('common.status.custom')}</option>
                  </select>
                  <span className="onboarding-hint">
                    {t('onboarding.step1.responseLanguageHint')}
                  </span>
                </div>

                {languageSelect === CUSTOM_LANGUAGE_SENTINEL && (
                  <div className="onboarding-field">
                    <label className="onboarding-label" htmlFor={customLanguageInputId}>
                      {t('common.language.responseLabel')}
                    </label>
                    <input
                      id={customLanguageInputId}
                      data-testid="onboarding-custom-language"
                      type="text"
                      className="onboarding-input"
                      value={customLanguage}
                      maxLength={32}
                      placeholder={t('common.language.customPlaceholder')}
                      onChange={(event) => setCustomLanguage(event.target.value)}
                    />
                    <span className="onboarding-hint">{t('common.language.customHint')}</span>
                  </div>
                )}
              </div>

              <footer className="onboarding-footer onboarding-footer--single">
                <button
                  type="button"
                  className="orin-glass-button orin-glass-button--primary onboarding-cta"
                  data-testid="onboarding-next"
                  onClick={handleNext}
                >
                  {t('onboarding.step1.continueButton')}
                </button>
              </footer>
            </div>
          )}

          {currentStep === 2 && (
            <div className="onboarding-step-body" data-testid="onboarding-step-2">
              <div className="onboarding-hero onboarding-hero--compact">
                <h1 ref={headingRef} tabIndex={-1} className="onboarding-heading">
                  {t('onboarding.step2.title')}
                </h1>
                <p className="onboarding-subtitle">{t('onboarding.step2.subtitle')}</p>
              </div>

              {isAutoReady && !showManualConnection ? (
                <div
                  className="onboarding-card onboarding-ready-card orin-glass-card"
                  data-testid="onboarding-auto-ready-card"
                >
                  <div className="onboarding-ready-card__badges">
                    <span className="onboarding-pill-badge onboarding-pill-badge--accent">
                      {sharedPoolReady
                        ? t('onboarding.step2.sharedPoolReadyBadge')
                        : cliReady && !personalProvidersReady
                          ? t('common.status.ready')
                          : t('common.status.connected')}
                    </span>
                    <span className="onboarding-pill-badge">
                      {t('header.modelPill.orinAuto')}
                    </span>
                  </div>

                  <h2 className="onboarding-card-title">
                    {sharedPoolReady
                      ? t('onboarding.step2.sharedPoolReadyTitle')
                      : cliReady && !personalProvidersReady
                        ? t('onboarding.step2.cliReadyTitle')
                        : t('onboarding.step2.personalReadyTitle')}
                  </h2>
                  <p className="onboarding-card-desc">
                    {sharedPoolReady
                      ? t('onboarding.step2.sharedPoolReadyDescription')
                      : cliReady && !personalProvidersReady
                        ? t('onboarding.step2.cliReadyDescription')
                        : t('onboarding.step2.personalReadyDescription')}
                  </p>

                  {cliReady && !sharedPoolReady && (
                    <p className="onboarding-ready-card__meta" data-testid="onboarding-cli-summary">
                      {t('onboarding.step2.cliDetectedList', {
                        clis: authenticatedClis.map((cli) => cli.label).join(', '),
                      })}
                    </p>
                  )}

                  <div className="onboarding-ready-card__actions">
                    <button
                      type="button"
                      className="orin-glass-button orin-glass-button--primary onboarding-cta"
                      data-testid="onboarding-next"
                      onClick={handleNext}
                    >
                      {t('onboarding.step2.instantContinue')}
                    </button>
                    <button
                      type="button"
                      className="onboarding-link-btn"
                      data-testid="onboarding-change-connection"
                      onClick={() => {
                        setShowManualConnection(true)
                        setErrorMessage(null)
                      }}
                    >
                      {t('common.actions.change')}
                    </button>
                  </div>
                </div>
              ) : (
                <div className="onboarding-connection-stack">
                  {/* Card 1: Paste one API Key */}
                  <div
                    className="onboarding-card orin-glass-card"
                    data-testid="onboarding-api-key-card"
                  >
                    <div className="onboarding-card__head">
                      <div>
                        <h2 className="onboarding-card-title">
                          {t('onboarding.step2.providerPickerTitle')}
                        </h2>
                        <p className="onboarding-card-desc">
                          {t('onboarding.step2.providerPickerSubtitle')}
                        </p>
                      </div>
                      <a
                        className="onboarding-ext-link"
                        href={selectedCloudMeta.keyUrl}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid="onboarding-provider-key-link"
                      >
                        {t('common.actions.open')}
                      </a>
                    </div>

                    <div
                      className="onboarding-provider-grid"
                      role="group"
                      aria-label={t('onboarding.step2.providerPickerTitle')}
                    >
                      {CLOUD_PROVIDERS.map((provider) => {
                        const selected = selectedProvider === provider.value
                        return (
                          <button
                            key={provider.value}
                            type="button"
                            className={`onboarding-provider-chip${selected ? ' is-selected' : ''}`}
                            aria-pressed={selected}
                            data-testid={`onboarding-provider-${provider.value}`}
                            onClick={() => {
                              setSelectedProvider(provider.value)
                              setErrorMessage(null)
                              setConnectionVerified(false)
                            }}
                          >
                            <span className="onboarding-provider-chip__name">{provider.label}</span>
                          </button>
                        )
                      })}
                    </div>

                    <p className="onboarding-hint">{t(selectedCloudMeta.descriptionKey)}</p>

                    <div className="onboarding-field" {...protectedSecret}>
                      <label className="onboarding-label" htmlFor={apiKeyInputId}>
                        {t('onboarding.step2.apiKeyLabel')}
                      </label>
                      <div className="onboarding-key-row">
                        <div className="onboarding-key-input-wrap">
                          <input
                            id={apiKeyInputId}
                            data-testid="onboarding-api-key-input"
                            type={showKey ? 'text' : 'password'}
                            className="onboarding-input onboarding-input--masked"
                            value={apiKey}
                            autoComplete="off"
                            placeholder={t('onboarding.step2.apiKeyPlaceholder')}
                            onChange={(event) => {
                              setApiKey(event.target.value)
                              setConnectionVerified(false)
                              setErrorMessage(null)
                            }}
                          />
                          <button
                            type="button"
                            className="onboarding-key-toggle"
                            data-testid="onboarding-toggle-key-visibility"
                            aria-label={
                              showKey
                                ? t('onboarding.step2.hideApiKey')
                                : t('onboarding.step2.showApiKey')
                            }
                            aria-pressed={showKey}
                            onClick={() => setShowKey((prev) => !prev)}
                          >
                            {showKey ? (
                              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                                <path
                                  d="M3 3l18 18M10.58 10.58a2 2 0 102.83 2.83M9.88 5.09A10.94 10.94 0 0112 5c7 0 10 7 10 7a18.2 18.2 0 01-3.16 4.19M6.61 6.61A13.53 13.53 0 002 12s3 7 10 7a9.74 9.74 0 004.39-1.03"
                                  stroke="currentColor"
                                  strokeWidth="1.75"
                                  strokeLinecap="round"
                                  strokeLinejoin="round"
                                />
                              </svg>
                            ) : (
                              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                                <path
                                  d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z"
                                  stroke="currentColor"
                                  strokeWidth="1.75"
                                  strokeLinecap="round"
                                  strokeLinejoin="round"
                                />
                                <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.75" />
                              </svg>
                            )}
                          </button>
                        </div>

                        <button
                          type="button"
                          className="orin-glass-button orin-glass-button--primary"
                          data-testid="onboarding-connect-provider"
                          disabled={testingConnection}
                          onClick={handleConnectCloudProvider}
                        >
                          {testingConnection
                            ? t('onboarding.step2.connectingButton')
                            : t('onboarding.step2.connectButton')}
                        </button>
                      </div>
                    </div>
                  </div>

                  {/* Card 2: Existing AI account (CLIs) */}
                  <div
                    className="onboarding-card orin-glass-card"
                    data-testid="onboarding-cli-card"
                  >
                    <h2 className="onboarding-card-title">
                      {cliReady
                        ? t('onboarding.step2.cliReadyTitle')
                        : t('onboarding.step2.existingAccountTitle')}
                    </h2>
                    <p className="onboarding-card-desc">
                      {cliReady
                        ? t('onboarding.step2.cliReadyDescription')
                        : t('onboarding.step2.existingAccountHint')}
                    </p>
                    <div className="onboarding-cli-list">
                      {CLI_PROVIDERS.map((cli) => {
                        const snapshot = cliStatuses[cli.id]
                        const isReady =
                          snapshot?.authenticated === true ||
                          (onboardingStatus?.available_clis ?? []).includes(cli.id)
                        const isSelected = selectedCli === cli.id
                        return (
                          <button
                            key={cli.id}
                            type="button"
                            className={`onboarding-cli-item${isSelected ? ' is-selected' : ''}${isReady ? ' is-ready' : ''}`}
                            data-testid={`onboarding-cli-${cli.id}`}
                            aria-pressed={isSelected}
                            disabled={!isReady}
                            onClick={() => {
                              setSelectedCli(cli.id)
                              setConnectionVerified(true)
                              setErrorMessage(null)
                            }}
                          >
                            <span className="onboarding-cli-item__name">{cli.label}</span>
                            <span className="onboarding-pill-badge">
                              {statusLoading
                                ? t('common.status.loading')
                                : isReady
                                  ? t('common.status.ready')
                                  : t('common.status.notConfigured')}
                            </span>
                          </button>
                        )
                      })}
                    </div>
                  </div>

                  {/* Collapsed Accordion: Local & Advanced Providers */}
                  <div
                    className="onboarding-card onboarding-accordion orin-glass-card"
                    data-testid="onboarding-advanced-providers"
                  >
                    <button
                      type="button"
                      className="onboarding-accordion__trigger"
                      aria-expanded={advancedOpen}
                      data-testid="onboarding-advanced-toggle"
                      onClick={() => setAdvancedOpen((prev) => !prev)}
                    >
                      <span>{t('onboarding.step2.advancedProvidersToggle')}</span>
                      <span
                        className={`onboarding-accordion__chevron${advancedOpen ? ' is-open' : ''}`}
                        aria-hidden="true"
                      >
                        <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                          <path
                            d="M4 6l4 4 4-4"
                            stroke="currentColor"
                            strokeWidth="1.6"
                            strokeLinecap="round"
                            strokeLinejoin="round"
                          />
                        </svg>
                      </span>
                    </button>

                    {advancedOpen && (
                      <div className="onboarding-accordion__body">
                        <div className="onboarding-provider-grid">
                          {ADVANCED_PROVIDERS.map((provider) => {
                            const selected = advancedProvider === provider.value
                            return (
                              <button
                                key={provider.value}
                                type="button"
                                className={`onboarding-provider-chip${selected ? ' is-selected' : ''}`}
                                aria-pressed={selected}
                                data-testid={`onboarding-provider-${provider.value}`}
                                onClick={() => handleSelectAdvancedProvider(provider.value)}
                              >
                                <span className="onboarding-provider-chip__name">
                                  {provider.label}
                                </span>
                              </button>
                            )
                          })}
                        </div>

                        <p className="onboarding-hint">{t(selectedAdvancedMeta.descriptionKey)}</p>

                        <div className="onboarding-field">
                          <label className="onboarding-label" htmlFor={advancedUrlInputId}>
                            {t('onboarding.step2.baseUrlLabel')}
                          </label>
                          <input
                            id={advancedUrlInputId}
                            data-testid="onboarding-advanced-base-url"
                            type="url"
                            className="onboarding-input"
                            value={advancedBaseUrl}
                            placeholder={t('onboarding.step2.baseUrlPlaceholder')}
                            onChange={(event) => {
                              setAdvancedBaseUrl(event.target.value)
                              setConnectionVerified(false)
                              setErrorMessage(null)
                            }}
                          />
                        </div>

                        {advancedProvider !== 'ollama' && (
                          <div className="onboarding-field" {...protectedSecret}>
                            <label className="onboarding-label" htmlFor={advancedKeyInputId}>
                              {t('onboarding.step2.apiKeyLabel')}
                            </label>
                            <input
                              id={advancedKeyInputId}
                              data-testid="onboarding-advanced-api-key"
                              type="password"
                              className="onboarding-input"
                              value={advancedApiKey}
                              autoComplete="off"
                              placeholder={t('onboarding.step2.apiKeyPlaceholder')}
                              onChange={(event) => {
                                setAdvancedApiKey(event.target.value)
                                setConnectionVerified(false)
                                setErrorMessage(null)
                              }}
                            />
                          </div>
                        )}

                        <div className="onboarding-accordion__actions">
                          <button
                            type="button"
                            className="orin-glass-button"
                            data-testid="onboarding-test-advanced"
                            disabled={testingConnection}
                            onClick={handleTestAdvancedProvider}
                          >
                            {testingConnection
                              ? t('common.actions.testing')
                              : t('common.actions.test')}
                          </button>
                        </div>
                      </div>
                    )}
                  </div>

                  {connectionVerified && (
                    <div
                      className="onboarding-status-banner onboarding-status-banner--success"
                      role="status"
                      data-testid="onboarding-connection-verified"
                    >
                      {t('common.status.connected')}
                    </div>
                  )}

                  {errorMessage && (
                    <div
                      className="onboarding-status-banner onboarding-status-banner--error"
                      role="alert"
                    >
                      {errorMessage}
                    </div>
                  )}
                </div>
              )}

              <footer className="onboarding-footer">
                <button
                  type="button"
                  className="orin-glass-button"
                  data-testid="onboarding-back"
                  onClick={handleBack}
                >
                  {t('common.actions.back')}
                </button>

                {(!isAutoReady || showManualConnection) && (
                  <div className="onboarding-footer__right">
                    <button
                      type="button"
                      className="onboarding-link-btn"
                      data-testid="onboarding-skip-connection"
                      onClick={handleNext}
                    >
                      {t('onboarding.step2.skipForNow')}
                    </button>
                    {connectionVerified && (
                      <button
                        type="button"
                        className="orin-glass-button orin-glass-button--primary"
                        data-testid="onboarding-next"
                        onClick={handleNext}
                      >
                        {t('common.actions.continue')}
                      </button>
                    )}
                  </div>
                )}
              </footer>

              {(!isAutoReady || showManualConnection) && (
                <p className="onboarding-skip-hint">{t('onboarding.step2.skipHint')}</p>
              )}
            </div>
          )}

          {currentStep === 3 && (
            <div className="onboarding-step-body" data-testid="onboarding-step-3">
              <div className="onboarding-hero onboarding-hero--pulse">
                <div className="onboarding-pulse-stage">
                  <PulseAvatar
                    family={mascotFamily}
                    preset={mascotPreset}
                    state={previewingVoice ? 'speaking' : 'idle'}
                    size={92}
                    name={previewPulseName}
                    testId="onboarding-pulse-preview"
                  />
                  <button
                    type="button"
                    className={`orin-glass-button onboarding-voice-btn${previewingVoice ? ' is-speaking' : ''}`}
                    data-testid="onboarding-preview-voice"
                    onClick={handlePreviewVoice}
                  >
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden="true">
                      <path
                        d="M11 5L6 9H2v6h4l5 4V5zM15.54 8.46a5 5 0 010 7.07M19.07 4.93a10 10 0 010 14.14"
                        stroke="currentColor"
                        strokeWidth="1.75"
                        strokeLinecap="round"
                        strokeLinejoin="round"
                      />
                    </svg>
                    <span>
                      {previewingVoice
                        ? t('pulse.voice.playingPreview')
                        : t('onboarding.step3.previewVoiceButton')}
                    </span>
                  </button>
                </div>

                <h1 ref={headingRef} tabIndex={-1} className="onboarding-heading">
                  {t('onboarding.step3.title')}
                </h1>
                <p className="onboarding-subtitle">{t('onboarding.step3.subtitle')}</p>
              </div>

              <div className="onboarding-card orin-glass-card">
                <div className="onboarding-avatar-header">
                  <span className="onboarding-label">{t('onboarding.step3.avatarSectionTitle')}</span>
                </div>

                <div className="onboarding-avatar-grid" data-testid="onboarding-plush-gallery">
                  {PULSE_PLUSH_PRESETS.map((preset) => {
                    const selected = mascotFamily === 'plush' && mascotPreset === preset
                    const tileKey = `plush:${preset}`
                    const tileActive = selected || hoveredAvatarTile === tileKey
                    return (
                      <button
                        key={preset}
                        type="button"
                        className={`onboarding-avatar-option${selected ? ' is-selected' : ''}`}
                        aria-pressed={selected}
                        data-testid={`onboarding-avatar-${preset}`}
                        onMouseEnter={() => setHoveredAvatarTile(tileKey)}
                        onMouseLeave={() =>
                          setHoveredAvatarTile((cur) => (cur === tileKey ? null : cur))
                        }
                        onFocus={() => setHoveredAvatarTile(tileKey)}
                        onBlur={() =>
                          setHoveredAvatarTile((cur) => (cur === tileKey ? null : cur))
                        }
                        onClick={() => handleSelectAvatarPreset('plush', preset)}
                      >
                        <PulseAvatar
                          family="plush"
                          preset={preset}
                          state="idle"
                          size={52}
                          reducedMotion={tileActive ? undefined : true}
                          decorative
                        />
                        <span className="onboarding-avatar-option__name">
                          {t(PLUSH_NAME_KEYS[preset])}
                        </span>
                        <span className="onboarding-avatar-option__desc">
                          {t(PLUSH_DESC_KEYS[preset])}
                        </span>
                      </button>
                    )
                  })}
                </div>

                <div className="onboarding-avatar-header">
                  <span className="onboarding-label">{t('onboarding.step3.familyClassics')}</span>
                  <div
                    className="onboarding-family-tabs orin-glass-pill"
                    role="tablist"
                    aria-label={t('onboarding.step3.familyClassics')}
                  >
                    <button
                      type="button"
                      role="tab"
                      aria-selected={mascotFamily === 'orb'}
                      className={`onboarding-family-tabs__btn${mascotFamily === 'orb' ? ' is-active' : ''}`}
                      data-testid="onboarding-family-orb"
                      onClick={() => handleSelectFamily('orb')}
                    >
                      {t('onboarding.step3.familyOrbs')}
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={mascotFamily === 'mascot'}
                      className={`onboarding-family-tabs__btn${mascotFamily === 'mascot' ? ' is-active' : ''}`}
                      data-testid="onboarding-family-mascot"
                      onClick={() => handleSelectFamily('mascot')}
                    >
                      {t('onboarding.step3.familyMascots')}
                    </button>
                  </div>
                </div>

                {classicFamilyTab === 'orb' ? (
                  <div className="onboarding-avatar-grid" data-testid="onboarding-orbs-gallery">
                    {PULSE_ORB_PRESETS.map((preset) => {
                      const selected = mascotFamily === 'orb' && mascotPreset === preset
                      const tileKey = `orb:${preset}`
                      const tileActive = selected || hoveredAvatarTile === tileKey
                      return (
                        <button
                          key={preset}
                          type="button"
                          className={`onboarding-avatar-option${selected ? ' is-selected' : ''}`}
                          aria-pressed={selected}
                          data-testid={`onboarding-avatar-${preset}`}
                          onMouseEnter={() => setHoveredAvatarTile(tileKey)}
                          onMouseLeave={() =>
                            setHoveredAvatarTile((cur) => (cur === tileKey ? null : cur))
                          }
                          onFocus={() => setHoveredAvatarTile(tileKey)}
                          onBlur={() =>
                            setHoveredAvatarTile((cur) => (cur === tileKey ? null : cur))
                          }
                          onClick={() => handleSelectAvatarPreset('orb', preset)}
                        >
                          <PulseAvatar
                            family="orb"
                            preset={preset}
                            state="idle"
                            size={44}
                            reducedMotion={tileActive ? undefined : true}
                            decorative
                          />
                          <span className="onboarding-avatar-option__name">
                            {t(ORB_NAME_KEYS[preset])}
                          </span>
                          <span className="onboarding-avatar-option__desc">
                            {t(ORB_DESC_KEYS[preset])}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                ) : (
                  <div className="onboarding-avatar-grid" data-testid="onboarding-mascots-gallery">
                    {PULSE_MASCOT_PRESETS.map((preset) => {
                      const selected = mascotFamily === 'mascot' && mascotPreset === preset
                      const tileKey = `mascot:${preset}`
                      const tileActive = selected || hoveredAvatarTile === tileKey
                      return (
                        <button
                          key={preset}
                          type="button"
                          className={`onboarding-avatar-option${selected ? ' is-selected' : ''}`}
                          aria-pressed={selected}
                          data-testid={`onboarding-avatar-${preset}`}
                          onMouseEnter={() => setHoveredAvatarTile(tileKey)}
                          onMouseLeave={() =>
                            setHoveredAvatarTile((cur) => (cur === tileKey ? null : cur))
                          }
                          onFocus={() => setHoveredAvatarTile(tileKey)}
                          onBlur={() =>
                            setHoveredAvatarTile((cur) => (cur === tileKey ? null : cur))
                          }
                          onClick={() => handleSelectAvatarPreset('mascot', preset)}
                        >
                          <PulseAvatar
                            family="mascot"
                            preset={preset}
                            state="idle"
                            size={44}
                            reducedMotion={tileActive ? undefined : true}
                            decorative
                          />
                          <span className="onboarding-avatar-option__name">
                            {t(MASCOT_NAME_KEYS[preset])}
                          </span>
                          <span className="onboarding-avatar-option__desc">
                            {t(MASCOT_DESC_KEYS[preset])}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                )}

                <div className="onboarding-field">
                  <label className="onboarding-label" htmlFor={pulseNameInputId}>
                    {t('onboarding.step3.pulseNameLabel')}
                  </label>
                  <input
                    id={pulseNameInputId}
                    data-testid="onboarding-pulse-name"
                    type="text"
                    className="onboarding-input"
                    value={pulseName}
                    maxLength={60}
                    placeholder={t('onboarding.step3.pulseNamePlaceholder')}
                    onChange={(event) => setPulseName(event.target.value)}
                  />
                </div>
              </div>

              <div className="onboarding-card orin-glass-card">
                <div className="onboarding-goals-head">
                  <h2 className="onboarding-card-title">{t('onboarding.step3.goalsTitle')}</h2>
                  <p className="onboarding-card-desc">{t('onboarding.step3.goalsSubtitle')}</p>
                </div>

                <div className="onboarding-goals-grid">
                  {GOAL_CHIPS.map((goal) => {
                    const selected = selectedGoals.includes(goal.id)
                    return (
                      <button
                        key={goal.id}
                        type="button"
                        className={`onboarding-goal-chip${selected ? ' is-selected' : ''}`}
                        aria-pressed={selected}
                        data-testid={`onboarding-goal-${goal.id}`}
                        onClick={() => handleToggleGoal(goal.id)}
                      >
                        {t(goal.labelKey)}
                      </button>
                    )
                  })}
                </div>

                <div className="onboarding-field">
                  <input
                    id={customGoalInputId}
                    data-testid="onboarding-custom-goal"
                    type="text"
                    className="onboarding-input"
                    value={customGoal}
                    maxLength={120}
                    aria-label={t('onboarding.step3.goalsTitle')}
                    placeholder={t('onboarding.step3.customGoalPlaceholder')}
                    onChange={(event) => setCustomGoal(event.target.value)}
                  />
                </div>
              </div>

              <footer className="onboarding-footer">
                <button
                  type="button"
                  className="orin-glass-button"
                  data-testid="onboarding-back"
                  onClick={handleBack}
                >
                  {t('common.actions.back')}
                </button>

                <button
                  type="button"
                  className="orin-glass-button orin-glass-button--primary onboarding-cta"
                  data-testid="onboarding-finish"
                  disabled={finishing}
                  onClick={handleFinishOnboarding}
                >
                  {finishing
                    ? t('onboarding.step3.finishingButton')
                    : t('onboarding.step3.finishButton')}
                </button>
              </footer>
            </div>
          )}
        </motion.section>
      </main>
    </div>
  )
}
